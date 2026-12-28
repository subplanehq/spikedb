
import pyarrow as pa
import pytest

import arterydb
from arterydb import migrate

lancedb = pytest.importorskip("lancedb")
pytest.importorskip("lance")

ROWS = [
    {"id": i, "text": f"row {i}", "vector": [float(i), 1.0, -i / 2], "small": i % 7, "ok": i % 2 == 0}
    for i in range(300)
]


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "db"
    lancedb.connect(path).create_table("docs", data=ROWS)
    return path


def files(path):
    return {p: p.read_bytes() for p in path.rglob("*") if p.is_file() and ".lance" in str(p)}


def test_one_command_then_only_the_import_changes(source, capsys):
    before = files(source)
    assert migrate.main([str(source)]) == 0
    assert "docs.lance: 300 rows" in capsys.readouterr().out
    assert files(source) == before

    def nearest(module):
        table = module.connect(source).open_table("docs")
        return table.search([7.0, 1.0, -3.0]).where("ok").limit(5).to_list()

    assert nearest(arterydb) == nearest(lancedb)
    assert arterydb.connect(source).open_table("docs").to_arrow().to_pylist() == ROWS


def test_deleted_rows_and_nulls(source, tmp_path):
    table = lancedb.connect(source).open_table("docs")
    table.delete("id < 100")
    table.add([{"id": 1000, "vector": [1.0, 2.0, 3.0]}])
    assert migrate.main([str(source / "docs.lance"), "--to", str(tmp_path / "new")]) == 0
    copied = arterydb.connect(tmp_path / "new").open_table("docs")
    assert copied.to_arrow().to_pylist() == table.to_arrow().to_pylist()


def test_the_index_metric_carries_over(source):
    table = lancedb.connect(source).open_table("docs")
    table.create_index(metric="cosine", num_partitions=1, num_sub_vectors=1)
    assert migrate.main([str(source)]) == 0
    copied = arterydb.connect(source).open_table("docs")
    assert copied.schema.field("vector").metadata[b"artery.metric"] == b"cosine"
    [nearest] = copied.search([0.0, 1.0, 0.0]).limit(1).to_list()
    assert nearest["_distance"] == pytest.approx(0.0, abs=1e-6) and nearest["id"] == 0


def test_text_settings_carry_over(source):
    table = lancedb.connect(source).create_table("notes", [{"file": "hr.pdf", "text": "Refunds"}, {"file": "b", "text": "hr"}])
    table.create_index("text", config=lancedb.index.FTS(stem=False, max_token_length=None))
    assert migrate.main([str(source)]) == 0
    copied = arterydb.connect(source).open_table("notes")
    for query, files in (("hr", ["b"]), ("refund", []), ("refunds", ["hr.pdf"])):
        for t in (table, copied):
            assert [row["file"] for row in t.search(query, query_type="fts").to_list()] == files


def test_positions_and_stop_words_carry_over(tmp_path):
    table = lancedb.connect(tmp_path).create_table("notes", [{"text": "quick the brown"}, {"text": "quick brown"}])
    table.create_index("text", config=lancedb.index.FTS(with_position=True, custom_stop_words=["brown"]))
    assert migrate.main([str(tmp_path)]) == 0
    copied = arterydb.connect(tmp_path).open_table("notes")
    for query, found in (("brown", 0), ("the", 1), ('"quick the"', 1), ('"the quick"', 0), ('"quick brown"', 2)):
        for t in (table, copied):
            assert len(t.search(query, query_type="fts").to_list()) == found, query


def test_tokenizers_carry_over(tmp_path):
    db = lancedb.connect(tmp_path)
    settings = {
        "code": {"analyzer": "code", "split_identifiers": True},
        "grams": {"base_tokenizer": "ngram", "ngram_min_length": 2},
        "french": {"language": "French"},
        "icu": {"base_tokenizer": "icu"},
    }
    for name, chosen in settings.items():
        db.create_table(name, [{"text": "parseReply"}, {"text": "les élèves"}]).create_index("text", config=lancedb.index.FTS(**chosen))
    assert migrate.main([str(tmp_path)]) == 0
    for name, words in (("code", ["reply", "élève"]), ("grams", ["ly", "le"]), ("french", ["les", "élève", "reply"]), ("icu", ["parsereply", "les"])):
        for word in words:
            found = [
                sorted(row["text"] for row in each.open_table(name).search(word, query_type="fts").to_list())
                for each in (db, arterydb.connect(tmp_path))
            ]
            assert found[0] == found[1]


def test_a_smaller_encoding_keeps_the_nearest_row(source):
    assert migrate.main([str(source), "--encoding", "i8"]) == 0
    copied = arterydb.connect(source).open_table("docs")
    assert copied.schema.field("vector").metadata[b"artery.encoding"] == b"i8"
    assert copied.search([299.0, 1.0, -149.5]).limit(1).to_list()[0]["id"] == 299


@pytest.mark.parametrize("encoding", ["f32", "i8"])
def test_vectors_of_bytes_stay_bytes(tmp_path, encoding):
    path = tmp_path / "db"
    rows = [{"id": i, "vector": [i, 255 - i]} for i in range(200)]
    lancedb.connect(path).create_table("t", data=rows)
    assert migrate.main([str(path), "--encoding", encoding]) == 0

    def nearest(module):
        return [row["_distance"] for row in module.connect(path).open_table("t").search([9, 9]).limit(5).to_list()]

    copied = arterydb.connect(path).open_table("t")
    assert copied.schema.field("vector").type == pa.list_(pa.uint8(), 2) and copied.to_arrow().to_pylist() == rows
    assert nearest(arterydb) == nearest(lancedb)


MAP = pa.map_(pa.string(), pa.int64())


def test_uint64_and_map_migrate_natively(tmp_path):
    path = tmp_path / "db"
    rows = pa.table(
        {
            "id": [1, 2, 3],
            "u": pa.array([0, 2**63, 2**64 - 1], pa.uint64()),
            "m": pa.array([[("k", 1), ("v", 2)], [("k", 3)], None], MAP),
            "vector": pa.array([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]], pa.list_(pa.float32(), 2)),
        }
    )
    lancedb.connect(path).create_table("t", data=rows)
    assert migrate.main([str(path)]) == 0
    copied = arterydb.connect(path).open_table("t")
    assert copied.schema.field("u").type == pa.uint64()
    assert copied.schema.field("m").type == MAP
    assert copied.to_arrow().to_pylist() == rows.to_pylist()


def test_unsupported_columns_stop_the_table_unless_skipped(tmp_path, monkeypatch, capsys):
    path = tmp_path / "db"
    rows = pa.table({"id": [1], "vector": pa.array([[1.0, 2.0]], pa.list_(pa.float32(), 2))})
    lancedb.connect(path).create_table("t", data=rows)

    union_type = pa.union([pa.field("a", pa.int32()), pa.field("b", pa.string())], mode="sparse")
    real_open = migrate._open_lance

    class WithUnion:
        def __init__(self, inner):
            self._inner = inner
            self.schema = pa.schema(
                [inner.schema.field("id"), pa.field("u", union_type), inner.schema.field("vector")]
            )

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(migrate, "_open_lance", lambda p: WithUnion(real_open(p)))

    assert migrate.main([str(path)]) == 1
    error = capsys.readouterr().err
    assert "'u' has type" in error and "union" in error and "--skip-unsupported" in error
    assert [p.name for p in path.iterdir()] == ["t.lance"]

    assert migrate.main([str(path), "--skip-unsupported"]) == 0
    assert "without u" in capsys.readouterr().out
    assert arterydb.connect(path).open_table("t").schema.names == ["id", "vector"]


def test_a_failed_run_leaves_nothing_behind(source, monkeypatch, capsys):
    monkeypatch.setattr(migrate, "_verify", lambda *a: (_ for _ in ()).throw(migrate.MigrationError("checked")))
    assert migrate.main([str(source)]) == 1
    assert "checked" in capsys.readouterr().err
    assert [p.name for p in source.iterdir()] == ["docs.lance"]


def test_never_overwrites_an_existing_table(source, capsys):
    assert migrate.main([str(source)]) == 0
    assert migrate.main([str(source)]) == 1
    assert "exists already" in capsys.readouterr().err


def test_empty_table(tmp_path):
    schema = pa.schema([("id", pa.int64()), ("vector", pa.list_(pa.float32(), 4))])
    lancedb.connect(tmp_path).create_table("empty", schema=schema)
    assert migrate.main([str(tmp_path)]) == 0
    assert arterydb.connect(tmp_path).open_table("empty").count_rows() == 0


def test_names_what_is_missing(tmp_path, source, capsys):
    assert migrate.main([str(tmp_path / "nowhere")]) == 1
    assert migrate.main([str(source), "--table", "other"]) == 1
    assert "no such table: other" in capsys.readouterr().err
