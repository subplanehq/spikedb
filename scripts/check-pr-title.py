#!/usr/bin/env python3

from __future__ import annotations

import argparse
import os
import re
import sys
import unittest
from pathlib import Path

MAX_LENGTH = 100
SHAPE = "type(scope)!: description"
TYPES = ("feat", "fix", "perf", "refactor", "docs", "test", "build", "ci", "chore", "revert", "style")
FIXED_SCOPES = frozenset(
    {
        "agents",
        "abi",
        "bench",
        "bindings",
        "deps",
        "docs",
        "format",
        "lint",
        "migrate",
        "node",
        "pr-title",
        "python",
        "safety",
        "smoke",
        "test",
        "tools",
        "typos",
        "wasm",
    }
)
TITLE = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()]*)\))?(?P<bang>!)?: (?P<description>.+)$")
SCOPE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def derived_scopes(root: Path) -> frozenset[str]:
    scopes: set[str] = set()
    packages = root / "pkg"
    if packages.is_dir():
        for entry in packages.iterdir():
            if entry.is_dir() and (entry / "package.blood").is_file():
                scopes.add(entry.name)
    return frozenset(scopes)


def allowed_scopes(root: Path) -> frozenset[str]:
    return derived_scopes(root) | FIXED_SCOPES


def check_title(title: str, scopes: frozenset[str]) -> list[str]:
    errors: list[str] = []
    if not title.strip():
        return [f"title is empty; expected `{SHAPE}`"]
    if title != title.strip():
        errors.append("title has leading or trailing whitespace")
    if len(title) > MAX_LENGTH:
        errors.append(f"title is {len(title)} characters; the limit is {MAX_LENGTH}")
    match = TITLE.match(title.strip())
    if not match:
        errors.append(f"title does not match `{SHAPE}` (a space must follow the colon)")
        return errors
    kind = match.group("type")
    if kind not in TYPES:
        errors.append(f"unknown type `{kind}`; allowed: {', '.join(TYPES)}")
    scope = match.group("scope")
    if scope is not None:
        entries = [entry.strip() for entry in scope.split(",")]
        for entry in entries:
            if not entry:
                errors.append("empty scope entry")
            elif not SCOPE_NAME.match(entry):
                errors.append(f"scope `{entry}` must be lowercase letters, digits and hyphens")
            elif entry not in scopes:
                errors.append(f"unknown scope `{entry}`; allowed: {', '.join(sorted(scopes))}")
    description = match.group("description")
    if description != description.lstrip():
        errors.append("exactly one space must follow the colon")
    first = description.lstrip()[:1]
    if first and first.isalpha() and not first.islower():
        errors.append("description must start with a lowercase letter")
    if description.rstrip().endswith("."):
        errors.append("description must not end with a period")
    return errors


class SelfTest(unittest.TestCase):
    scopes = frozenset({"core", "storage", "format", "engine", "docs", "lint", "pr-title", "tools"})

    def test_accepts(self) -> None:
        for title in (
            "feat(core): add bitemporal range filter",
            "fix(storage,core): flush pending WAL entries",
            "refactor!: drop legacy sidecar reader",
            "ci(lint): add title policy",
            "docs: describe the local gate",
            "perf(engine)!: stream batch writes",
            "chore: bump dependency versions",
            "revert(format): restore section 4 wording",
            "fix(storage): handle 3xx redirects from remote endpoints",
        ):
            with self.subTest(title=title):
                self.assertEqual(check_title(title, self.scopes), [])

    def test_rejects(self) -> None:
        for title in (
            "",
            "Add a feature",
            "feature(core): add filter",
            "feat(unknown): add filter",
            "feat(core): Add filter",
            "feat(core): add filter.",
            "feat(core):add filter",
            "feat(core):  add filter",
            "feat(Core): add filter",
            "feat(core,): add filter",
            "feat(): add filter",
            " feat(core): add filter",
            "feat(core): " + "x" * 100,
            "FEAT(core): add filter",
            "feat(core)!!: add filter",
        ):
            with self.subTest(title=title):
                self.assertNotEqual(check_title(title, self.scopes), [])

    def test_derived_scopes_cover_packages(self) -> None:
        root = repo_root()
        scopes = allowed_scopes(root)
        for scope in derived_scopes(root):
            self.assertIn(scope, scopes)
        for scope in ("core", "format", "kernel", "vector", "graph", "text", "filter", "fusion", "storage", "webfs", "engine", "capi"):
            self.assertIn(scope, scopes)


def self_test() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SelfTest)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Check a pull request title against the commit convention.")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--title", help="title to check; defaults to the PR_TITLE environment variable")
    parser.add_argument("positional_title", nargs="?", help="title to check")
    parser.add_argument("--list-scopes", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    scopes = allowed_scopes(repo_root())
    if args.list_scopes:
        print("\n".join(sorted(scopes)))
        return 0
    if args.title is not None:
        title = args.title
    elif args.positional_title is not None:
        title = args.positional_title
    else:
        title = os.environ.get("PR_TITLE", "")
    errors = check_title(title, scopes)
    if errors:
        print(f"PR title: {title!r}", file=sys.stderr)
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        print(f"expected `{SHAPE}`, for example `feat(core): add bitemporal range filter`", file=sys.stderr)
        return 1
    print(f"PR title ok: {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
