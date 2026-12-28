#!/usr/bin/env python3

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path

MAX_LINES = 800
ROOTS = (
    "pkg",
    "bindings/python/arterydb",
    "bindings/node/src",
    "bindings/wasm/src",
)
EXTENSIONS = (".blood", ".py", ".ts", ".c")

LEGACY_MAX_LINES: dict[str, int] = {
    "pkg/capi/capi.blood": 937,
    "pkg/engine/engine.blood": 1010,
    "pkg/storage/s3.blood": 1393,
    "pkg/storage/storage.blood": 1772,
    "pkg/text/search.blood": 1127,
}


def is_production(rel: str) -> bool:
    if not rel.endswith(EXTENSIONS):
        return False
    if not any(rel == root or rel.startswith(root + "/") for root in ROOTS):
        return False
    parts = rel.split("/")
    if "tests" in parts[:-1]:
        return False
    name = parts[-1]
    if name.endswith(("_tests.blood", "_bench.blood", "_test.py", ".test.ts")):
        return False
    if rel in (
        "pkg/text/snowball.blood",
        "pkg/text/languages.blood",
        "pkg/text/fold_table.blood",
        "pkg/text/icu_words.blood",
    ):
        return False
    return True


def line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def candidate_files(root: Path) -> list[str]:
    found: set[str] = set()
    for base in ROOTS:
        start = root / base
        if not start.exists():
            continue
        if start.is_file():
            rel = start.relative_to(root).as_posix()
            if is_production(rel):
                found.add(rel)
            continue
        for dirpath, dirnames, filenames in os.walk(start):
            dirnames.sort()
            for filename in sorted(filenames):
                rel = (Path(dirpath) / filename).relative_to(root).as_posix()
                if is_production(rel):
                    found.add(rel)
    return sorted(found)


def evaluate(sizes: dict[str, int], legacy: dict[str, int]) -> list[str]:
    problems: list[str] = []
    for rel in sorted(sizes):
        count = sizes[rel]
        if rel in legacy:
            ceiling = legacy[rel]
            if count > ceiling:
                problems.append(
                    f"{rel}: {count} lines exceeds legacy ceiling {ceiling}"
                )
            elif count <= MAX_LINES:
                problems.append(
                    f"{rel}: {count} lines is at or below {MAX_LINES}; remove it from LEGACY_MAX_LINES"
                )
        elif count > MAX_LINES:
            problems.append(
                f"{rel}: {count} lines exceeds the {MAX_LINES}-line ceiling"
            )
    for rel in sorted(legacy):
        if rel not in sizes:
            problems.append(
                f"{rel}: listed in LEGACY_MAX_LINES but no longer a production source file"
            )
    return problems


class SelfTest(unittest.TestCase):
    def test_production_filtering(self) -> None:
        accepted = [
            "pkg/core/core.blood",
            "pkg/storage/storage.blood",
            "bindings/python/arterydb/client.py",
            "bindings/node/src/index.ts",
            "bindings/wasm/src/browser.ts",
            "pkg/capi/capi.blood",
        ]
        rejected = [
            "pkg/core/tests/foo.blood",
            "pkg/core/tests/bar.py",
            "pkg/core/foo_tests.blood",
            "pkg/engine/foo_bench.blood",
            "bindings/python/arterydb/foo_test.py",
            "bindings/node/src/foo.test.ts",
            "pkg/text/snowball.blood",
            "pkg/text/languages.blood",
            "pkg/text/fold_table.blood",
            "pkg/text/icu_words.blood",
            "pkg/core/README.md",
            "bindings/wasm/test/extras.test.ts",
            "other/src/file.blood",
        ]
        for rel in accepted:
            with self.subTest(rel=rel):
                self.assertTrue(is_production(rel))
        for rel in rejected:
            with self.subTest(rel=rel):
                self.assertFalse(is_production(rel))

    def test_ceiling_and_ratchet(self) -> None:
        sizes = {
            "pkg/a/ok.blood": MAX_LINES,
            "pkg/a/new.blood": MAX_LINES + 1,
            "pkg/a/legacy_same.blood": 900,
            "pkg/a/legacy_shrunk.blood": 850,
            "pkg/a/legacy_grown.blood": 901,
            "pkg/a/legacy_under.blood": 800,
        }
        legacy = {
            "pkg/a/legacy_same.blood": 900,
            "pkg/a/legacy_shrunk.blood": 900,
            "pkg/a/legacy_grown.blood": 900,
            "pkg/a/legacy_under.blood": 900,
            "pkg/a/legacy_missing.blood": 1200,
        }
        self.assertEqual(
            evaluate(sizes, legacy),
            [
                "pkg/a/legacy_grown.blood: 901 lines exceeds legacy ceiling 900",
                "pkg/a/legacy_under.blood: 800 lines is at or below 800; remove it from LEGACY_MAX_LINES",
                "pkg/a/new.blood: 801 lines exceeds the 800-line ceiling",
                "pkg/a/legacy_missing.blood: listed in LEGACY_MAX_LINES but no longer a production source file",
            ],
        )

    def test_clean_tree_passes(self) -> None:
        sizes = {
            "pkg/a/ok.blood": 400,
            "pkg/a/legacy.blood": 820,
        }
        legacy = {"pkg/a/legacy.blood": 900}
        self.assertEqual(evaluate(sizes, legacy), [])

    def test_stale_legacy_entry(self) -> None:
        sizes = {"pkg/a/ok.blood": 400}
        legacy = {"pkg/a/gone.blood": 900}
        self.assertEqual(
            evaluate(sizes, legacy),
            [
                "pkg/a/gone.blood: listed in LEGACY_MAX_LINES but no longer a production source file"
            ],
        )

    def test_line_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.blood"
            path.write_text("one\ntwo\nthree\n", encoding="utf-8")
            self.assertEqual(line_count(path), 3)


def self_test() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SelfTest)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Enforce the 800-line production source ceiling with a legacy ratchet."
    )
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--root", default=None)
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    root = Path(args.root) if args.root else Path(__file__).resolve().parent.parent
    files = candidate_files(root)
    sizes = {rel: line_count(root / rel) for rel in files}
    problems = evaluate(sizes, LEGACY_MAX_LINES)
    for problem in problems:
        print(problem)
    if problems:
        print(f"check-file-sizes: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print(
        f"check-file-sizes: {len(sizes)} production file(s) within ceilings ({len(LEGACY_MAX_LINES)} legacy)",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
