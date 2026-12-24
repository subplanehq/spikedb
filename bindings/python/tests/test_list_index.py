"""Searching a list column gives the same rows with its index as without, whatever the items are, and LanceDB's."""

import datetime as dt
import os
import random

import pyarrow as pa
import pytest

import arterydb

SEED = int(os.environ.get("ARTERYDB_FUZZ_SEED", "1"))
ROUNDS = int(os.environ.get("ARTERYDB_LIST_ROUNDS", "30"))
ROWS = 4000


def text(x: int) -> str:
    return "" if x == 0 else f"label {x}" * (1 + x % 3)


# An item for each number, and the SQL for it.
KINDS = {
    "string": (pa.string(), text, lambda x: f"'{text(x)}'"),
    "large_string": (pa.large_string(), text, lambda x: f"'{text(x)}'"),
    "int8": (pa.int8(), lambda x: x % 200 - 100, lambda x: str(x % 200 - 100)),
    "uint16": (pa.uint16(), lambda x: x * 9, lambda x: str(x * 9)),
    "int64": (pa.int64(), lambda x: x - 2000, lambda x: str(x - 2000)),
    "uint64": (pa.uint64(), lambda x: x * 2**48, lambda x: str(x * 2**48)),
    "bool": (pa.bool_(), lambda x: x % 2 == 1, lambda x: str(x % 2 == 1).lower()),
    "date": (pa.date32(), lambda x: dt.date(2020, 1, 1) + dt.timedelta(x), lambda x: f"date '{dt.date(2020, 1, 1) + dt.timedelta(x)}'"),
    "timestamp": (
        pa.timestamp("ms"),
        lambda x: dt.datetime(2020, 1, 1) + dt.timedelta(milliseconds=x),
        lambda x: f"timestamp '{dt.datetime(2020, 1, 1) + dt.timedelta(milliseconds=x)}'",
    ),
    "float": (pa.float32(), lambda x: x / 4, lambda x: str(x / 4)),
}


def test_which_lists_have_an_index(tmp_path):
    rows = pa.table({
        "tags": pa.array([["a"]], pa.list_(pa.string())),
        "days": pa.array([[1]], pa.list_(pa.date32())),
        "prices": pa.array([[1.5]], pa.list_(pa.float64())),
        "nested": pa.array([[["a"]]], pa.list_(pa.list_(pa.string()))),
    })
    table = arterydb.connect(tmp_path).create_table("t", rows)
    table.create_scalar_index("tags", index_type="LABEL_LIST")
    assert [(index.name, index.index_type) for index in table.list_indices()] == [("tags_idx", "LabelList"), ("days_idx", "LabelList")]
    assert table.count_rows("array_has(prices, 1.5) and array_has(tags, 'a') and array_length(nested) = 1") == 1


def kept(table, where: str) -> list[int]:
    return sorted(table.search().where(where).select(["id"]).limit(ROWS).to_arrow()["id"].to_pylist())


# Numbers in lists of a fixed length are vectors.
CASES = [(kind, False) for kind in KINDS] + [(kind, True) for kind in ("string", "bool", "date")]


@pytest.mark.parametrize("kind, fixed", CASES)
def test_index_and_scan_agree(tmp_path, kind, fixed):
    of, item, sql = KINDS[kind]
    rng = random.Random(SEED)

    def number() -> int:
        # A few common items, and thousands of rare ones.
        return rng.randrange(5) if rng.random() < 0.4 else rng.randrange(3000)

    def items():
        if rng.random() < 0.1:
            return None
        return [None if rng.random() < 0.05 else item(number()) for _ in range(3 if fixed else rng.randrange(6))]

    rows = pa.table({"id": range(ROWS), "l": pa.array([items() for _ in range(ROWS)], pa.list_(of, 3) if fixed else pa.list_(of))})
    db = arterydb.connect(tmp_path / "artery")
    logged, stored = db.create_table("logged", rows), db.create_table("stored", rows)
    stored.optimize()
    stored.delete("id % 10 = 3")
    logged.delete("id % 10 = 3")
    theirs = None
    if not fixed and kind not in ("uint64", "bool", "float"):
        lancedb = pytest.importorskip("lancedb")
        theirs = lancedb.connect(tmp_path / "lance").create_table("t", rows)
        if kind not in ("date", "timestamp"):
            theirs.create_index("l", config=lancedb.index.LabelList())
        theirs.delete("id % 10 = 3")

    for i in range(ROUNDS):
        wanted = [sql(number()) for _ in range(rng.randrange(1, 5))]
        plain = [f"array_has(l, {wanted[0]})", f"array_has_any(l, [{', '.join(wanted)}])", f"array_has_all(l, [{', '.join(wanted[:2])}])"][i % 3]
        found = kept(stored, plain)
        assert found == kept(logged, plain), (SEED, plain)
        if theirs is not None:
            assert found == kept(theirs, plain), (SEED, plain)
        nulls = f"array_has_{rng.choice(['any', 'all'])}(l, [null, {wanted[0]}])"
        for where in [f"NOT {plain}", f"{plain} AND id > 2000", f"{plain} OR l IS NULL", nulls, f"NOT {nulls}"]:
            assert kept(stored, where) == kept(logged, where), (SEED, where)
