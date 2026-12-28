#!/usr/bin/env python3
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ALLOWED = {
    "core": frozenset(),
    "kernel": frozenset(),
    "webfs": frozenset(),
    "format": frozenset({"core"}),
    "fusion": frozenset({"core"}),
    "graph": frozenset({"core", "format"}),
    "text": frozenset({"core", "format"}),
    "filter": frozenset({"core", "text"}),
    "vector": frozenset({"core", "format", "kernel"}),
    "storage": frozenset({"core", "format"}),
    "engine": frozenset(
        {
            "core",
            "format",
            "kernel",
            "vector",
            "graph",
            "text",
            "filter",
            "fusion",
            "storage",
        }
    ),
    "capi": frozenset({"core", "engine", "kernel", "webfs"}),
}

PURE_DIRS = (
    "core",
    "format",
    "kernel",
    "vector",
    "graph",
    "text",
    "filter",
    "fusion",
)

FORBIDDEN_TOKENS = ("std.sys.Fs", "http.Client")

DEPS_RE = re.compile(r"(?<![A-Za-z0-9_])deps\s*:\s*\[")
DEP_BLOCK_RE = re.compile(r"\bDep\s*\{([^{}]*)\}")
NAME_RE = re.compile(r'\bname\s*:\s*"([^"]+)"')


def extract_bracket_body(text, start):
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index]
    return None


def extract_artery_deps(text):
    match = DEPS_RE.search(text)
    if match is None:
        return []
    body = extract_bracket_body(text, match.end() - 1)
    if body is None:
        raise ValueError("unterminated deps list")
    deps = []
    for block in DEP_BLOCK_RE.findall(body):
        name_match = NAME_RE.search(block)
        if name_match is None:
            continue
        name = name_match.group(1)
        if name.startswith("artery."):
            deps.append(name[len("artery.") :])
    return deps


def check_dependencies(root):
    errors = []
    pkg_root = root / "pkg"
    if not pkg_root.is_dir():
        return [f"missing package directory: {pkg_root}"]
    for path in sorted(pkg_root.glob("*/package.blood")):
        package = path.parent.name
        if package not in ALLOWED:
            errors.append(f"{path}: unknown package {package}")
            continue
        try:
            deps = extract_artery_deps(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            errors.append(f"{path}: cannot parse package: {exc}")
            continue
        forbidden = sorted(set(deps) - ALLOWED[package])
        if forbidden:
            errors.append(
                f"{path}: package {package} may not depend on {', '.join(forbidden)}"
            )
    return errors


def check_io_isolation(root):
    errors = []
    for package in PURE_DIRS:
        package_dir = root / "pkg" / package
        if not package_dir.is_dir():
            continue
        for path in sorted(package_dir.rglob("*.blood")):
            if path.name.endswith("_tests.blood") or path.name.endswith("_bench.blood"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{path}: cannot read file: {exc}")
                continue
            for token in FORBIDDEN_TOKENS:
                if token in text:
                    relative = path.relative_to(root)
                    errors.append(f"{relative}: forbidden I/O reference {token}")
    return errors


def check_repo(root):
    return check_dependencies(root) + check_io_isolation(root)


def write_package(root, name, deps):
    package_dir = root / "pkg" / name
    package_dir.mkdir(parents=True, exist_ok=True)
    deps_text = ", ".join(f'Dep {{ name: "artery.{dep}" }}' for dep in deps)
    content = (
        "Package {\n"
        f'    name: "artery.{name}"\n'
        "    caps: []\n"
        f"    deps: [{deps_text}]\n"
        "}\n"
    )
    (package_dir / "package.blood").write_text(content, encoding="utf-8")


def make_repo(overrides=None):
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    for name, allowed in ALLOWED.items():
        deps = sorted(allowed) if overrides is None or name not in overrides else overrides[name]
        write_package(root, name, deps)
    return temp, root


class BoundaryTests(unittest.TestCase):
    def test_valid_repo_passes(self):
        temp, root = make_repo()
        with temp:
            self.assertEqual(check_repo(root), [])

    def test_forbidden_dependency_fails(self):
        temp, root = make_repo({"engine": ["core", "capi"]})
        with temp:
            errors = check_repo(root)
            self.assertTrue(errors)
            self.assertTrue(any("engine" in error and "capi" in error for error in errors))

    def test_core_cannot_depend_on_kernel(self):
        temp, root = make_repo({"core": ["kernel"]})
        with temp:
            errors = check_repo(root)
            self.assertTrue(any("core" in error and "kernel" in error for error in errors))

    def test_test_deps_are_ignored(self):
        temp, root = make_repo()
        with temp:
            path = root / "pkg" / "core" / "package.blood"
            path.write_text(
                'Package {\n'
                '    name: "artery.core"\n'
                '    deps: []\n'
                '    test_deps: [Dep { name: "artery.capi" }]\n'
                '}\n',
                encoding="utf-8",
            )
            self.assertEqual(check_repo(root), [])

    def test_nested_caps_in_deps_parse(self):
        text = (
            'Package {\n'
            '    name: "artery.engine"\n'
            '    deps: [\n'
            '        Dep { name: "artery.core" }\n'
            '        Dep { name: "artery.storage", caps: [.Clock, .Fs] }\n'
            '    ]\n'
            '}\n'
        )
        self.assertEqual(extract_artery_deps(text), ["core", "storage"])

    def test_io_reference_fails(self):
        temp, root = make_repo()
        with temp:
            leak = root / "pkg" / "core" / "leak.blood"
            leak.write_text("fn bad() { std.sys.Fs.read() }\n", encoding="utf-8")
            errors = check_repo(root)
            self.assertTrue(any("leak.blood" in error and "std.sys.Fs" in error for error in errors))

            leak.write_text("fn bad() { http.Client.get() }\n", encoding="utf-8")
            errors = check_repo(root)
            self.assertTrue(any("leak.blood" in error and "http.Client" in error for error in errors))

    def test_test_and_bench_files_are_ignored(self):
        temp, root = make_repo()
        with temp:
            (root / "pkg" / "core" / "io_tests.blood").write_text(
                "fn test() { std.sys.Fs.read() }\n", encoding="utf-8"
            )
            (root / "pkg" / "core" / "io_bench.blood").write_text(
                "fn bench() { http.Client.get() }\n", encoding="utf-8"
            )
            self.assertEqual(check_repo(root), [])

    def test_storage_may_use_io(self):
        temp, root = make_repo()
        with temp:
            (root / "pkg" / "storage" / "fs.blood").write_text(
                "fn read() { std.sys.Fs.read() }\n", encoding="utf-8"
            )
            self.assertEqual(check_repo(root), [])


def main(argv):
    if len(argv) == 2 and argv[1] == "--self-test":
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(BoundaryTests)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1
    if len(argv) != 1:
        print(f"usage: {argv[0]} [--self-test]", file=sys.stderr)
        return 2
    errors = check_repo(ROOT)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("boundary checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
