"""Recommendations: the dot product of a person's and an item's factors, without what they have seen."""

import numpy as np
import pyarrow as pa
import pytest
from corpus import nearest, recall

ITEMS, DIM = 10_000, 48


@pytest.fixture(scope="module")
def items():
    """Factors as matrix factorization makes them: a few directions matter most, and popular items are longer."""
    rng = np.random.default_rng(2)
    scale = np.linspace(1.0, 0.1, DIM)
    factors = rng.normal(size=(ITEMS, DIM)) * scale * rng.lognormal(0, 0.4, ITEMS)[:, None]
    return factors.astype("float32")


@pytest.fixture(scope="module")
def people():
    rng = np.random.default_rng(3)
    return (rng.normal(size=(30, DIM)) * np.linspace(1.0, 0.1, DIM)).astype("float32")


@pytest.fixture(scope="module")
def table(engine, shared_db, items):
    vectors = pa.FixedSizeListArray.from_arrays(pa.array(items.ravel()), DIM)
    rows = pa.table({"item": np.arange(ITEMS), "genre": np.arange(ITEMS) % 12, "vector": vectors})
    table = shared_db.create_table("items", data=rows)
    if engine == "arterydb":
        table.create_index(metric="dot")
    else:
        table.create_index(metric="dot", index_type="IVF_HNSW_SQ", num_partitions=1, vector_column_name="vector")
    return table


def test_the_best_items_for_a_person(table, items, people, timed):
    found = []
    for person in people:
        with timed("recommendations: top 10"):
            rows = table.search(person).metric("dot").limit(10).to_list()
        found.append([row["item"] for row in rows])
        assert rows[0]["_distance"] == pytest.approx(1 - items[rows[0]["item"]] @ person, rel=0.03)
    assert recall(found, [nearest(items, p, 10, "dot") for p in people]) >= 0.9


def test_nothing_already_seen(engine, table, items, people, timed):
    found, exact = [], []
    for person in people:
        seen = nearest(items, person, 300, "dot")
        with timed("recommendations: without 300 seen items"):
            rows = (
                table.search(person)
                .metric("dot")
                .where(f"item NOT IN ({', '.join(map(str, seen))})")
                .limit(10)
                .to_list()
            )
        found.append([row["item"] for row in rows])
        assert not set(found[-1]) & set(seen)
        exact.append(nearest(items, person, 10, "dot", ~np.isin(np.arange(ITEMS), seen)))
    # What was seen is what is nearest, the hardest case for a filter. LanceDB finds little over half.
    assert recall(found, exact) >= (0.8 if engine == "arterydb" else 0.5)


def test_items_like_this_one(table, items):
    [item] = table.search().where("item = 77").select(["vector"]).to_list()
    rows = table.search(item["vector"]).metric("dot").where("genre = 5").limit(5).to_list()
    assert len(rows) == 5 and all(row["genre"] == 5 for row in rows)


def test_a_new_item_without_factors_yet(db):
    table = db.create_table("items", data=[{"item": i, "vector": [float(i), 1.0]} for i in range(5)])
    table.add([{"item": 99, "vector": None}])
    for _ in range(2):
        assert [row["item"] for row in table.search([1.0, 0.0]).metric("dot").limit(10).to_list()] == [4, 3, 2, 1, 0]
        assert table.search().where("item = 99").to_list() == [{"item": 99, "vector": None}]
        table.optimize()


@pytest.mark.gap("one search takes one vector")
def test_a_nightly_batch_for_everyone(table, people):
    rows = table.search([p.tolist() for p in people]).metric("dot").limit(3).to_arrow()
    assert rows.num_rows == 3 * len(people)
