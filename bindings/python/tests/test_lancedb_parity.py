"""One set of tests, run against LanceDB itself and against ArteryDB: the drop-in promise."""

import importlib
import threading

import pyarrow as pa
import pytest

ROWS = [
    {"id": 0, "text": "red fish", "vector": [0.0, 1.0], "tag": "b", "x": 0.0, "ok": False},
    {"id": 1, "text": "blue fish", "vector": [1.0, 1.0], "tag": "a", "x": 0.5, "ok": True},
    {"id": 2, "text": "red dog", "vector": [2.5, 1.0], "tag": "b", "x": 1.0, "ok": False},
    {"id": 3, "text": "cat", "vector": [4.0, 1.0], "tag": "a", "x": 1.5, "ok": True},
    {"id": 4, "text": "bird's nest", "vector": [6.0, 1.0], "tag": "b", "x": 2.0, "ok": False},
]


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture
def db(module, tmp_path):
    return module.connect(tmp_path / "db")


@pytest.fixture
def table(db):
    return db.create_table("t", data=ROWS)


def ids(query):
    return [row["id"] for row in query.to_list()]


def test_rows_and_schema_round_trip(table):
    assert table.to_arrow().to_pylist() == ROWS
    assert table.schema.names == ["id", "text", "vector", "tag", "x", "ok"]
    assert table.schema.field("vector").type == pa.list_(pa.float32(), 2)
    assert table.schema.field("id").type == pa.int64()
    assert len(table) == 5


def test_vector_search(table):
    first, second = table.search([1.0, 1.0]).limit(2).to_list()
    assert first == {**ROWS[1], "_distance": 0.0}
    assert second == {**ROWS[0], "_distance": 1.0}
    assert len(table.search([1.0, 1.0]).to_list()) == 5


@pytest.mark.parametrize("metric, order, best", [("l2", [1, 0], 0.0), ("cosine", [1, 2], 0.0), ("dot", [4, 3], -6.0)])
def test_metrics_report_the_same_distance(table, metric, order, best):
    query = table.search([1.0, 1.0]).metric(metric).limit(2)
    assert ids(query) == order
    assert query.to_list()[0]["_distance"] == pytest.approx(best, abs=1e-6)


def test_accepts_numpy_and_arrow_vectors(table):
    numpy = pytest.importorskip("numpy")
    assert ids(table.search(numpy.array([1.0, 1.0])).limit(1)) == [1]
    assert ids(table.search(pa.array([1.0, 1.0])).limit(1)) == [1]


@pytest.mark.parametrize(
    "where, expected",
    [
        ("id > 2", [3, 4]),
        ("tag = 'a'", [1, 3]),
        ("tag = 'a' AND x >= 1.5", [3]),
        ("tag IN ('b') OR ok", [0, 1, 2, 3, 4]),
        ("NOT ok", [0, 2, 4]),
        ("text = 'bird''s nest'", [4]),
        ("id = 99", []),
    ],
)
def test_where(table, where, expected):
    assert sorted(ids(table.search([0.0, 0.0]).where(where).limit(5))) == expected
    assert ids(table.search().where(where)) == expected
    assert table.count_rows(where) == len(expected)


def test_filter_runs_before_ranking(table):
    assert ids(table.search([0.0, 1.0]).where("id >= 3").limit(1)) == [3]


def test_repeated_where_clauses_must_all_match(table):
    assert ids(table.search().where("id = 1 OR id = 3").where("x > 1")) == [3]


def test_select_row_id_and_offset(table):
    query = lambda: table.search([1.0, 1.0]).select(["id"]).limit(1)
    assert query().to_list() == [{"id": 1, "_distance": 0.0}]
    assert query().with_row_id(True).to_arrow().column_names == ["id", "_distance", "_rowid"]
    assert ids(query().offset(1)) == [0]
    assert ids(table.search().select(["id"]).limit(2).offset(4)) == [4]


def test_full_text_search(table):
    table.create_fts_index("text")
    rows = table.search("red", query_type="fts").limit(3).to_list()
    assert sorted(row["id"] for row in rows) == [0, 2]
    assert all(row["_score"] > 0 for row in rows)
    assert ids(table.search("cat").limit(3)) == [3]


def test_hybrid_search(table):
    table.create_fts_index("text")
    query = table.search(query_type="hybrid").vector([1.0, 1.0]).text("red").limit(3)
    rows = query.to_list()
    assert {row["id"] for row in rows} == {0, 1, 2}
    assert rows[0]["id"] == 0  # second by vector and first by text
    assert rows[0]["_relevance_score"] == pytest.approx(1 / 62 + 1 / 61, rel=1e-3)
    assert "_distance" not in rows[0] and "_score" not in rows[0]
    assert ids(table.search(query_type="hybrid").vector([1.0, 1.0]).text("red").where("id = 2")) == [2]


def test_add_fills_missing_columns_with_null(table):
    table.add([{"id": 9, "vector": [1, 2]}])
    [row] = table.search().where("id = 9").to_list()
    assert row == {"id": 9, "text": None, "vector": [1.0, 2.0], "tag": None, "x": None, "ok": None}
    assert table.count_rows("tag IS NULL") == 1


def test_overwrite(db, table):
    table.add(ROWS[:1], mode="overwrite")
    assert table.count_rows() == 1
    assert db.create_table("t", data=[{"other": 1}], mode="overwrite").schema.names == ["other"]


def test_delete(table):
    assert table.delete("id < 2").num_deleted_rows == 2
    assert table.delete("id = 99").num_deleted_rows == 0
    assert ids(table.search([0.0, 1.0]).limit(5)) == [2, 3, 4]


def test_search_is_the_same_before_and_after_optimize(table):
    before = table.search([1.0, 1.0]).where("id != 0").to_list()
    table.optimize()
    assert table.search([1.0, 1.0]).where("id != 0").to_list() == before


def test_tables_persist_and_reopen(module, db, table, tmp_path):
    del table
    again = module.connect(str(tmp_path / "db"))
    assert list(again.table_names()) == ["t"]
    assert again.open_table("t").count_rows() == 5
    assert again["t"].name == "t"


def test_several_users_of_one_table_see_each_others_rows(db, table):
    db.open_table("t").add([{"id": 9, "vector": [1, 2]}])
    assert db.open_table("t").count_rows() == 6


def test_a_table_works_from_several_threads(table):
    found = []
    work = lambda: found.extend(ids(table.search([1.0, 1.0]).limit(1))[0] for _ in range(20))
    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found == [1] * 80


def test_create_from_schema_then_add(db):
    schema = pa.schema([pa.field("id", pa.int64()), pa.field("vector", pa.list_(pa.float32(), 3))])
    table = db.create_table("empty", schema=schema)
    assert table.count_rows() == 0
    assert table.search([0.0, 0.0, 0.0]).to_list() == []
    table.add([{"id": 1, "vector": [1, 2, 3]}])
    assert ids(table.search([0.0, 0.0, 0.0])) == [1]


def test_create_from_pandas(db):
    pandas = pytest.importorskip("pandas")
    numpy = pytest.importorskip("numpy")
    table = db.create_table("p", data=pandas.DataFrame({"id": [1, 2], "vector": [numpy.zeros(3), numpy.ones(3)]}))
    frame = table.search([1.0, 1.0, 1.0]).limit(1).to_pandas()
    assert list(frame["id"]) == [2]


def test_drop_table(db, table):
    db.drop_table("t")
    assert list(db.table_names()) == []
    db.drop_table("t", ignore_missing=True)


def test_mistakes_raise_value_error(db, table):
    mistakes = [
        lambda: db.create_table("t", data=ROWS),
        lambda: db.create_table("new"),
        lambda: db.create_table("new", data=[]),
        lambda: db.create_table("a/b", data=ROWS),
        lambda: db.create_table("new", data=[{"vector": [1.0, 2.0]}, {"vector": [1.0]}]),
        lambda: db.open_table("missing"),
        lambda: db.drop_table("missing"),
        lambda: table.search([1.0]).to_list(),
        lambda: table.search([1.0, 1.0]).limit(0),
        lambda: table.search([1.0, 1.0]).where("nope = 1").to_list(),
        lambda: table.search().where("id ==== 1").to_list(),
        lambda: table.search([1.0, float("nan")]).to_list(),
        lambda: table.search("red", query_type="vector").to_list(),
        lambda: table.add([{"id": 1, "vector": [1.0, 2.0, 3.0]}]),
        lambda: table.add([{"id": 1, "unknown": 2}]),
    ]
    for number, mistake in enumerate(mistakes):
        with pytest.raises(ValueError):
            mistake()
            pytest.fail(f"mistake {number} went unnoticed")
    assert table.count_rows() == 5


def test_exist_ok_opens_the_existing_table(db, table):
    assert db.create_table("t", schema=table.schema, exist_ok=True).count_rows() == 5
