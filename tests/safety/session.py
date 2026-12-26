"""Runs a session through the Python package, noting what it was told: `python session.py ROOT STEPS`.

`session.mjs` does the same through the Node package. `STEPS` is JSON: see `STEPS` in test_safety.py.
"""

import json
import os
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "bindings/python"))

import pyarrow as pa

import arterydb
from arterydb.exceptions import PoisonedError

DIM = 8


def vector(i: int) -> list[float]:
    return [i * (i * (31 + j * j) + 7919 + 104729 * j) % 10007 / 10007 - 0.5 for j in range(DIM)]


def row(i: int) -> dict:
    return {
        "id": i,
        "tag": None if i % 7 == 0 else ["red", "green", "blue"][i % 3],
        "text": f"word{i} common w{i % 50}",
        "score": i / 4,
        "even": i % 2 == 0,
        "vector": vector(i),
    }


SCHEMA = pa.schema([
    ("id", pa.int64()), ("tag", pa.string()), ("text", pa.string()), ("score", pa.float64()),
    ("even", pa.bool_()), ("vector", pa.list_(pa.float32(), DIM)),
])


def rows(first: int, end: int) -> pa.Table:
    return pa.Table.from_pylist([row(i) for i in range(first, end)], schema=SCHEMA)


def version_with(table, count: int) -> int:
    """The newest version with so many rows, or 0, which there never is."""
    old = table._db.open_table("t")
    for version in reversed(table.list_versions()):
        old.checkout(version["version"])
        if old.count_rows() == count:
            return version["version"]
    return 0


def main(root: str, steps: list) -> None:
    notes = os.open(f"{root}/notes", os.O_WRONLY | os.O_CREAT | os.O_APPEND)

    def note(text: str) -> None:
        os.write(notes, f"{text}\n".encode())

    db, table, branch = None, None, None
    for at, (what, *arguments) in enumerate(steps):
        note(f"begin {at}")
        try:
            if what == "heal":
                os.write(notes, b"heal\n")
            db = db or arterydb.connect(root)
            if what == "create":
                table = db.create_table("t", rows(*arguments))
            elif what == "overwrite":
                table = db.create_table("t", rows(*arguments), mode="overwrite")
            elif what == "drop":
                table = None
                db.drop_table("t")
            elif what in ("reopen", "heal"):
                if branch is not None:
                    branch.close()
                    branch = None
                if table is not None:
                    table.close()
                table = None
                table = db.open_table("t")
            elif what == "branch_create":
                branch = table.branches.create(arguments[0])
            elif what == "branch_add":
                branch.add(rows(*arguments))
            elif what == "branch_optimize":
                branch.optimize()
            elif what == "branch_delete":
                if branch is not None:
                    branch.close()
                    branch = None
                table.branches.delete(arguments[0])
            elif what == "add":
                table.add(rows(*arguments))
            elif what == "delete":
                table.delete("id >= {} and id < {}".format(*arguments))
            elif what == "merge":
                merge = table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all()
                merge.execute(rows(*arguments))
            elif what == "replace":
                merge = table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all()
                merge.when_not_matched_by_source_delete().execute(rows(*arguments))
            elif what == "optimize":
                table.optimize()
            elif what == "restore":
                table.restore(version_with(table, arguments[1] - arguments[0]))
            elif what == "clean":
                table.optimize(cleanup_older_than=timedelta(0))
            elif what == "index":
                table.create_index(**arguments[0])
            note(f"done {at}")
        except PoisonedError:
            note(f"unknown {at}")
        except (arterydb.exceptions.ArteryError, AttributeError) as e:
            # A drop that fails may have got as far as removing the table.
            note(f"{'unknown' if what == 'drop' else 'failed'} {at} {type(e).__name__}: {e}")
        if table is not None:
            try:
                note(f"rows {table.count_rows()}")
            except arterydb.exceptions.ArteryError as e:
                note(f"uncounted {type(e).__name__}: {e}")


if __name__ == "__main__":
    main(sys.argv[1], json.loads(sys.argv[2]))
