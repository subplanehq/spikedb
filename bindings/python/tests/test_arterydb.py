"""Behavior that is ArteryDB's own, or where it differs from LanceDB on purpose."""

import gc

import numpy as np
import pyarrow as pa
import pytest

import arterydb
from arterydb.exceptions import CorruptError, DimensionError, FilterError, InvalidInputError, NotFoundError
from arterydb.rerankers import LinearCombinationReranker, RRFReranker

ROWS = [{"id": i, "text": f"word{i} shared", "vector": [float(i), 1.0]} for i in range(20)]


@pytest.fixture
def db(tmp_path):
    return arterydb.connect(tmp_path)


@pytest.fixture
def table(db):
    return db.create_table("t", data=ROWS)


def test_refuses_remote_databases():
    with pytest.raises(ValueError, match="local directories"):
        arterydb.connect("s3://bucket/db")


def test_errors_carry_the_librarys_message_and_type(db, table):
    with pytest.raises(DimensionError, match="2"):
        table.search([1.0, 2.0, 3.0]).to_list()
    with pytest.raises(FilterError):
        table.search().where("id = = 1").to_list()
    with pytest.raises(NotFoundError):
        db.open_table("missing")


@pytest.mark.parametrize("encoding", ["f32", "f16", "i8", "bit"])
@pytest.mark.parametrize("metric", ["l2", "cosine", "dot"])
def test_encoding_and_metric_from_the_schema(db, encoding, metric):
    metadata = {"artery.encoding": encoding, "artery.metric": metric}
    schema = pa.schema(
        [pa.field("id", pa.int64()), pa.field("vector", pa.list_(pa.float32(), 8), metadata=metadata)]
    )
    rows = [{"id": i, "vector": [1.0 if j == i else -1.0 for j in range(8)]} for i in range(8)]
    table = db.create_table("t", data=rows, schema=schema)
    table.optimize()
    assert table.schema.field("vector").metadata == {k.encode(): v.encode() for k, v in metadata.items()}
    assert table.search(rows[3]["vector"]).limit(1).to_list()[0]["id"] == 3


def test_create_index_changes_the_metric_searches_use(table):
    table.create_index(metric="cosine", encoding="i8")
    metadata = table.schema.field("vector").metadata
    assert (metadata[b"artery.metric"], metadata[b"artery.encoding"]) == (b"cosine", b"i8")
    [row] = table.search([0.0, 5.0]).limit(1).to_list()
    assert row["id"] == 0 and row["_distance"] == pytest.approx(0.0, abs=1e-4)


def test_a_filter_column_keeps_filtered_searches_exact_enough(db):
    rng = np.random.default_rng(3)
    vectors = rng.normal(size=(20_000, 16)).astype("f4")
    shop = np.arange(len(vectors)) % 8
    ids = np.arange(len(vectors))
    column = pa.FixedSizeListArray.from_arrays(pa.array(vectors.ravel()), 16)
    table = db.create_table("t", data=pa.table({"id": ids, "shop": [f"s{i}" for i in shop], "vector": column}))
    table.create_index(metric="l2", filter_column="shop")
    for where, keep in {
        "shop = 's3'": shop == 3,
        "shop = 's3' AND id < 6000": (shop == 3) & (ids < 6000),
        "shop IN ('s3', 's4')": (shop == 3) | (shop == 4),
        "shop = 's3' OR id < 1000": (shop == 3) | (ids < 1000),
        "id >= 0": ids >= 0,
    }.items():
        hits = 0
        for query in rng.normal(size=(40, 16)).astype("f4"):
            distance = np.where(keep, ((vectors - query) ** 2).sum(axis=1), np.inf)
            found = table.search(query).where(where).limit(10).to_arrow()["id"].to_pylist()
            assert keep[found].all()
            hits += len(set(found) & set(np.argsort(distance)[:10].tolist()))
        assert hits >= 380, where
    with pytest.raises(ValueError, match="nope"):
        table.create_index(filter_column="nope")


@pytest.mark.parametrize("reranker", [RRFReranker(K=10), LinearCombinationReranker(weight=0.5)])
def test_rerankers_put_a_row_found_both_ways_first(table, reranker):
    query = table.search(query_type="hybrid").vector([4.0, 1.0]).text("word4").rerank(reranker)
    assert query.limit(3).to_list()[0]["id"] == 4


def test_hybrid_needs_both_halves(table):
    with pytest.raises(ValueError, match="needs a vector"):
        table.search("words", query_type="hybrid").to_list()
    with pytest.raises(ValueError, match="needs text"):
        table.search(query_type="hybrid").vector([1.0, 1.0]).to_list()


def test_refuses_what_it_would_get_wrong(table):
    with pytest.raises(NotImplementedError):
        table.search([1.0, 1.0]).where("id = 1", prefilter=False)
    with pytest.raises(NotImplementedError, match="one vector"):
        table.search([[1.0, 1.0], [2.0, 1.0]], query_type="hybrid")
    with pytest.raises(ValueError, match="one dimension"):
        table.search(pytest.importorskip("numpy").zeros((1, 1, 2)))
    with pytest.raises(TypeError, match="string"):
        table.search().select({"double": 2})
    with pytest.raises(ValueError, match="_distance"):
        table.search([1.0, 1.0]).select({"_distance": "id"})
    with pytest.raises(ValueError, match="neither a column nor a metric"):
        table.create_index("nope")
    with pytest.raises(NotImplementedError, match="relevance score"):
        RRFReranker(return_score="all")
    with pytest.warns(UserWarning, match="no 'jieba/default' tokenizer"):
        table.create_fts_index("text", base_tokenizer="jieba/default")
    with pytest.raises(InvalidInputError, match="'m' has type"):
        table._db.create_table("u", data=pa.table({"m": pa.array([[("k", 1)]], pa.map_(pa.string(), pa.int64()))}))


def test_keeps_types_but_for_layouts_and_vectors(db):
    rows = pa.table(
        {
            "small": pa.array([1], pa.int8()),
            "half": pa.array([0.5], pa.float32()),
            "tag": pa.array(["a"]).dictionary_encode(),
            "vector": pa.array([[1, 2]], pa.list_(pa.float64())),
        }
    )
    table = db.create_table("w", data=rows)
    assert table.schema.types == [pa.int8(), pa.float32(), pa.string(), pa.list_(pa.float32(), 2)]
    assert table.to_arrow().to_pylist() == [{"small": 1, "half": 0.5, "tag": "a", "vector": [1.0, 2.0]}]


def test_a_dropped_and_recreated_table_is_reopened(db, table):
    db.drop_table("t")
    with pytest.raises(NotFoundError):
        table.count_rows()
    db.create_table("t", data=ROWS[:3])
    assert table.count_rows() == 3


def test_a_forgotten_table_releases_its_lock(db, tmp_path):
    for _ in range(3):
        db.create_table("t", data=ROWS, mode="overwrite")
        gc.collect()
        assert arterydb.connect(tmp_path).open_table("t").count_rows() == 20


def test_close_then_use_reopens(table):
    table.close()
    assert table.count_rows() == 20


def test_to_pydantic(table):
    pydantic = pytest.importorskip("pydantic")

    class Row(pydantic.BaseModel):
        id: int
        text: str

    assert table.search([3.0, 1.0]).limit(1).to_pydantic(Row) == [Row(id=3, text="word3 shared")]


def test_refuses_two_columns_with_one_name(table):
    twice = pa.table([pa.array([1]), pa.array([2]), pa.array([[1.0, 2.0]])], names=["id", "id", "vector"])
    with pytest.raises(InvalidInputError, match="same name"):
        table.add(twice)
    assert table.count_rows() == 20


def test_refuses_bytes_as_a_vector(table):
    with pytest.raises(TypeError):
        table.search(b"12345678")


def test_one_filter_cannot_undo_another(table):
    escaping = table.search().where("id = 1").where("id = 1) OR (id = 2")
    with pytest.raises(FilterError, match="parentheses"):
        escaping.to_list()
    assert table.search().where("text != ')'").where("(id = 1 OR id = 2)").to_arrow().num_rows == 2


def test_returns_every_row_without_a_limit(table):
    table.add([{"id": i, "text": "extra", "vector": [0.0, 0.0]} for i in range(5000)])
    assert table.to_arrow().num_rows == 5020
    assert table.search("extra").limit(None).to_arrow().num_rows == 5000
    table.optimize()
    assert table.search().where("text = 'extra'").to_arrow().num_rows == 5000


def test_an_overwrite_shows_in_open_tables_and_a_failed_one_changes_nothing(db):
    table = db.create_table("t", data=[{"id": 1}])
    db.create_table("t", data=[{"other": "a"}, {"other": "b"}], mode="overwrite")
    assert table.schema.names == ["other"] and table.count_rows() == 2
    table.add([{"other": "c"}])
    assert db.open_table("t").count_rows("other = 'c'") == 1
    f16 = pa.field("v", pa.list_(pa.float32(), 2), metadata={"artery.encoding": "f16"})
    with pytest.raises(InvalidInputError):  # the library refuses it, not Python
        db.create_table("t", data=[{"v": [1e30, 1.0]}], schema=pa.schema([f16]), mode="overwrite")
    assert table.count_rows() == 3


def test_verify_finds_damage(db, tmp_path):
    table = db.create_table("t", data=[{"id": 1, "text": "unmistakable", "vector": [1.0, 2.0]}])
    table.optimize()
    table.verify()
    table.close()
    [segment] = tmp_path.rglob("seg-*.art")
    data = segment.read_bytes()
    segment.write_bytes(data.replace(b"unmistakable", b"unmistakabbe"))
    assert segment.read_bytes() != data
    with pytest.raises(CorruptError):
        db.open_table("t").verify()


@pytest.mark.parametrize("how, vectors", [("fill", [[1, 2], [1, 0], [0, 0]]), ("drop", [[1, 2]]), ("null", [[1, 2], None, None])])
def test_bad_vectors_of_bytes(tmp_path, how, vectors):
    rows = [{"vector": [1, 2]}, {"vector": [1]}, {"vector": None}]
    table = arterydb.connect(tmp_path / "db").create_table("t", data=rows, on_bad_vectors=how)
    assert table.schema.field("vector").type == pa.list_(pa.uint8(), 2)
    assert [row["vector"] for row in table.to_arrow().to_pylist()] == vectors


def test_a_filter_that_few_rows_pass_finds_the_nearest_in_a_large_table(db):
    """Large enough that its rows have regions, which such a search goes by."""
    rng = np.random.default_rng(4)
    rows, dim = 66_000, 768
    basis = rng.normal(size=(24, dim)).astype("f4")
    vectors = rng.normal(size=(rows, 24)).astype("f4") @ basis + rng.normal(size=(rows, dim)).astype("f4") * 0.5
    label = rng.integers(100, size=rows)
    i8 = {"artery.encoding": "i8", "artery.metric": "cosine"}
    schema = pa.schema([("id", pa.int64()), ("label", pa.int64()), pa.field("vector", pa.list_(pa.float32(), dim), metadata=i8)])
    table = db.create_table("large", schema=schema)
    column = pa.FixedSizeListArray.from_arrays(pa.array(vectors.reshape(-1)), dim)
    table.add(pa.table({"id": np.arange(rows), "label": label, "vector": column}, schema=schema))
    table.optimize()
    unit = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    hits = 0
    for i in range(100):
        query = vectors[i] + rng.normal(size=dim).astype("f4") * 0.5
        passing = np.flatnonzero(label == i)
        want = passing[np.argsort(-(unit[passing] @ query))[:10]]
        found = table.search(query).where(f"label = {i}").limit(10).to_arrow().column("id").to_pylist()
        assert len(found) == 10 and all(label[x] == i for x in found)
        hits += len(set(found) & set(want.tolist()))
    assert hits >= 950
