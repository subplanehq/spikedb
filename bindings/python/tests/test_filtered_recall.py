"""A filtered search of a large table finds nearly all of the nearest at the default `ef`, whatever the filter goes by."""

import numpy as np
import pyarrow as pa
import pytest

import arterydb

ROWS, DIM, TOPICS = 70_000, 256, 50  # From 65,536 rows on, a table has regions.


@pytest.fixture(scope="module")
def searched(tmp_path_factory):
    rng = np.random.default_rng(7)
    # Topics lie along a few directions, and what a row says about its topic along others.
    broad, narrow = rng.normal(size=(24, DIM)), rng.normal(size=(60, DIM))
    centers = rng.normal(size=(TOPICS, 24))
    topic = rng.integers(TOPICS, size=ROWS)
    rows = (centers[topic] + rng.normal(size=(ROWS, 24)) * 0.4) @ broad + rng.normal(size=(ROWS, 60)) @ narrow * 0.35
    rows = (rows + rng.normal(size=(ROWS, DIM)) * 0.5).astype("f4")
    rows /= np.linalg.norm(rows, axis=1, keepdims=True)
    luck = rng.integers(100, size=ROWS)
    vector = pa.field("vector", pa.list_(pa.float32(), DIM), metadata={"artery.metric": "cosine"})
    schema = pa.schema([("id", pa.int64()), ("topic", pa.int64()), ("luck", pa.int64()), vector])
    values = pa.FixedSizeListArray.from_arrays(pa.array(rows.ravel()), DIM)
    table = arterydb.connect(tmp_path_factory.mktemp("recall"), auto_optimize=False).create_table("t", schema=schema)
    table.add(pa.table([pa.array(np.arange(ROWS)), pa.array(topic), pa.array(luck), values], schema=schema))
    table.optimize()
    asked = rng.integers(ROWS, size=60)
    queries = rows[asked] + rng.normal(size=(60, DIM)).astype("f4") * 0.02
    return table, rows, {"topic": topic, "luck": luck}, topic[asked], queries


@pytest.mark.parametrize("width", [2, 5, 10])  # Of 50 topics or 100 random labels, how many pass.
@pytest.mark.parametrize("kind", ["random", "own topic", "other topic"])
def test_filters_of_every_kind_keep_recall(searched, kind, width):
    table, rows, labels, own, queries = searched
    found = 0
    for i, query in enumerate(queries):
        column, count = ("luck", 100) if kind == "random" else ("topic", TOPICS)
        first = {"random": i, "own topic": own[i], "other topic": own[i] + TOPICS // 2}[kind] % count
        first = min(first, count - width)
        passes = (labels[column] >= first) & (labels[column] < first + width)
        nearest = np.argsort(np.where(passes, -(rows @ query), np.inf))[:10]
        where = f"{column} >= {first} AND {column} < {first + width}"
        got = table.search(query).where(where).select(["id"]).limit(10).to_arrow()["id"].to_pylist()
        assert len(got) == 10 and passes[got].all()
        found += len(set(got) & set(nearest.tolist()))
    assert found >= 0.95 * 10 * len(queries), f"{kind}, {width} of {count} labels: {found / 10 / len(queries):.3f}"
