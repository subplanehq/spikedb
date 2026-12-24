"""Moving an existing LanceDB database over with one command, then asking both the same things."""

import datetime

import lancedb
import numpy as np
import pytest
from arterydb import migrate
from corpus import Embedder, functions

import arterydb

pytest.importorskip("lance")


@pytest.fixture(scope="module")
def code():
    found = functions()[:3000]
    embed = Embedder(f["doc"] for f in found)
    return [{"id": i, **f, "vector": embed(f["doc"])} for i, f in enumerate(found)]


@pytest.fixture(scope="module")
def moved(code, tmp_path_factory):
    """A LanceDB table with a history: rows added in parts, deleted, updated and indexed."""
    path = tmp_path_factory.mktemp("db")
    old = lancedb.connect(path).create_table("code", data=code[:2000])
    old.add(code[2000:])
    old.delete("id % 10 = 3")
    old.update(where="path = 'os.py'", values={"path": "posix.py"})
    old.create_index(metric="cosine", index_type="IVF_HNSW_SQ", num_partitions=1, vector_column_name="vector")
    old.create_fts_index("code", stem=False, remove_stop_words=False, ascii_folding=False)
    assert migrate.main([str(path)]) == 0
    return old, arterydb.connect(path).open_table("code")


def test_every_row_arrives_unchanged(moved):
    old, new = moved
    by_id = lambda table: {row["id"]: row for row in table.to_arrow().to_pylist()}
    assert by_id(new) == by_id(old)


def test_searches_give_the_same_neighbors(moved, code):
    old, new = moved
    shared = 0
    for f in code[::100]:
        ask = lambda table: {r["id"] for r in table.search(f["vector"]).metric("cosine").limit(10).to_list()}
        shared += len(ask(old) & ask(new))
    assert shared >= 0.9 * 10 * len(code[::100])


@pytest.mark.parametrize(
    "where", ["path = 'posix.py'", "line < 100 AND name LIKE 'get%'", "path IN ('ast.py', 'bdb.py')"]
)
def test_filters_choose_the_same_rows(moved, where):
    old, new = moved
    ask = lambda table: sorted(r["id"] for r in table.search().where(where).to_list())
    assert ask(new) == ask(old) != []


def test_text_searches_find_the_same_rows(moved):
    old, new = moved
    for words in ("socket timeout", "encoding", "raise ValueError"):
        ask = lambda table: {
            r["id"] for r in table.search(words, query_type="fts", fts_columns="code").limit(3000).to_list()
        }
        assert ask(new) == ask(old) != set()


def test_the_moved_table_keeps_working(moved, code):
    _, new = moved
    rows = new.count_rows()
    new.add([{**code[0], "id": 99_999}])
    assert new.search(code[0]["vector"]).where("id = 99999").limit(1).to_list()[0]["_distance"] == pytest.approx(
        0, abs=1e-5
    )
    new.delete("id = 99999")
    new.optimize()
    assert new.count_rows() == rows


def test_dates_tags_and_nested_columns_move_too(tmp_path):
    rows = [
        {"id": 1, "at": datetime.datetime(2026, 1, 1), "tags": ["a", None], "meta": {"page": 3, "raw": b"\xff"}},
        {"id": 2, "at": None, "tags": [], "meta": {"page": None, "raw": b""}},
    ]
    lancedb.connect(tmp_path).create_table("events", data=[{**row, "vector": np.ones(4, dtype="float32")} for row in rows])
    assert migrate.main([str(tmp_path)]) == 0
    old = lancedb.connect(tmp_path).open_table("events")
    new = arterydb.connect(tmp_path).open_table("events")
    assert new.schema == old.schema
    assert new.to_arrow().to_pylist() == old.to_arrow().to_pylist()
