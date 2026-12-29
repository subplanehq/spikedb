"""Regression tests for handle lifetimes, Arrow metadata, FFI trap checks and validation."""

import asyncio
import ctypes
import threading
import time

import pyarrow as pa
import pytest

import arterydb
from arterydb import _arrow, _handles, _native, migrate
from arterydb.embeddings import TextEmbeddingFunction, get_registry
from arterydb.embeddings.base import EmbeddingFunctionConfig
from arterydb.exceptions import ArteryError, InvalidInputError


def test_database_connect_cleans_up_when_auto_optimize_fails(tmp_path, monkeypatch):
    calls = []
    real_call = _native.call

    def tracking(name, *arguments):
        calls.append(name)
        if name == "artery_set_auto_optimize":
            raise ArteryError("cannot configure")
        return real_call(name, *arguments)

    monkeypatch.setattr(_native, "call", tracking)
    with pytest.raises(ArteryError, match="cannot configure"):
        _handles.Database(str(tmp_path), auto_optimize=False)
    assert calls.count("artery_disconnect") == 1


def test_database_connect_cleans_up_when_verify_on_open_fails(tmp_path, monkeypatch):
    calls = []
    real_call = _native.call

    def tracking(name, *arguments):
        calls.append(name)
        if name == "artery_set_verify_on_open":
            raise ArteryError("cannot verify")
        return real_call(name, *arguments)

    monkeypatch.setattr(_native, "call", tracking)
    with pytest.raises(ArteryError, match="cannot verify"):
        _handles.Database(str(tmp_path), verify_on_open=True)
    assert calls.count("artery_disconnect") == 1


def test_database_close_is_idempotent(tmp_path, monkeypatch):
    calls = []
    real_call = _native.call

    def tracking(name, *arguments):
        calls.append(name)
        return real_call(name, *arguments)

    monkeypatch.setattr(_native, "call", tracking)
    db = arterydb.connect(tmp_path)
    db.close()
    db.close()
    assert calls.count("artery_disconnect") == 1
    assert db._db._raw == 0
    assert not db._db._finalizer.alive


def test_table_releases_pinned_version_handles(tmp_path, monkeypatch):
    closed = []
    real_close = _handles.SharedTable.close

    def tracking_close(self):
        closed.append(self)
        return real_close(self)

    monkeypatch.setattr(_handles.SharedTable, "close", tracking_close)
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", [{"id": 1, "vector": [1.0, 2.0]}])
    table.add([{"id": 2, "vector": [3.0, 4.0]}])

    table.checkout(1)
    first = table._old
    assert first is not None and not first._table.closed
    table.checkout(2)
    second = table._old
    assert first._table.closed and second is not None and not second._table.closed

    table.checkout_latest()
    assert table._old is None and second._table.closed

    table.checkout(1)
    third = table._old
    table.restore(2)
    assert table._old is None and third._table.closed

    table.checkout(1)
    fourth = table._old
    assert fourth is not None
    table.close()
    assert fourth._table.closed
    assert not [key for key in _handles._closing if key[0] == db._db.key]
    assert len(closed) >= 5
    assert (table.version, table.count_rows()) == (1, 1)


def test_table_overwrite_releases_old_without_leaking(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", [{"id": 1, "vector": [1.0, 2.0]}])
    table.add([{"id": 2, "vector": [3.0, 4.0]}])
    table.checkout_latest()
    table.add([{"id": 3, "vector": [5.0, 6.0]}], mode="overwrite")
    assert table.count_rows() == 1 and table.to_arrow()["id"].to_pylist() == [3]
    assert table._old is None


class FakeDataset:
    schema = pa.schema([("id", pa.int64())])

    def list_indices(self):
        return []

    def count_rows(self):
        return 0

    def to_batches(self, **kwargs):
        return iter(())


def test_migrate_local_failure_closes_handles_and_cleans_staging(tmp_path, monkeypatch):
    source = tmp_path / "t.lance"
    source.mkdir()
    destination = tmp_path / "out"
    monkeypatch.setattr(migrate, "_open_lance", lambda path: FakeDataset())
    monkeypatch.setattr(
        migrate,
        "_verify",
        lambda *arguments: (_ for _ in ()).throw(migrate.MigrationError("checked")),
    )
    closed = []
    real_close = _handles.Database.close

    def tracking_close(self):
        closed.append(self.path)
        return real_close(self)

    monkeypatch.setattr(_handles.Database, "close", tracking_close)
    with pytest.raises(migrate.MigrationError, match="checked"):
        migrate.migrate_table(source, destination)
    assert len(closed) == 1
    assert not list(destination.glob(".arterydb-migrate-*"))
    assert not [key for key in _handles._closing if ".arterydb-migrate-" in str(key[0])]


class FakeTable:
    def __init__(self, fail):
        self.fail = fail
        self.closed = 0

    def create_fts_index(self, *arguments, **options):
        pass

    def add(self, data):
        if self.fail:
            raise migrate.MigrationError("add failed")

    def optimize(self):
        pass

    def close(self):
        self.closed += 1


class FakeDB:
    def __init__(self, table, fail):
        self.table = table
        self.fail = fail
        self.closed = 0
        self.dropped = []

    def table_names(self):
        return []

    def create_table(self, name, schema):
        return self.table

    def drop_table(self, name):
        self.dropped.append(name)

    def close(self):
        self.closed += 1


def test_migrate_remote_failure_closes_table_and_database(tmp_path, monkeypatch):
    source = tmp_path / "t.lance"
    source.mkdir()
    monkeypatch.setattr(migrate, "_open_lance", lambda path: FakeDataset())
    table = FakeTable(True)
    databases = []

    def fake_connect(destination, **options):
        db = FakeDB(table, True)
        databases.append(db)
        return db

    monkeypatch.setattr(migrate, "connect", fake_connect)
    monkeypatch.setattr(
        migrate,
        "_verify",
        lambda *arguments: (_ for _ in ()).throw(migrate.MigrationError("add failed")),
    )
    with pytest.raises(migrate.MigrationError, match="add failed"):
        migrate.migrate_table(source, "s3://bucket/db")
    assert len(databases) == 2
    assert all(db.closed == 1 for db in databases)
    assert databases[1].dropped == ["t"]
    assert table.closed >= 1


@pytest.mark.parametrize("old_encoding", ["f16", "i8"])
def test_altered_vector_back_to_f32_sets_f32_encoding(old_encoding):
    schema = pa.schema(
        [
            pa.field(
                "vector",
                pa.list_(pa.float32(), 2),
                metadata={
                    b"artery.encoding": old_encoding.encode(),
                    b"artery.metric": b"cosine",
                    b"custom": b"keep",
                },
            )
        ]
    )
    field = _arrow.altered(schema, "vector", pa.field("0", pa.list_(pa.float32(), 2)))
    assert field.metadata[b"artery.encoding"] == b"f32"
    assert field.metadata[b"artery.metric"] == b"cosine"
    assert field.metadata[b"custom"] == b"keep"


def test_altering_vector_round_trip_keeps_metric_and_updates_encoding(tmp_path):
    db = arterydb.connect(tmp_path)
    schema = pa.schema(
        [
            ("id", pa.int64()),
            pa.field(
                "vector",
                pa.list_(pa.float32(), 2),
                metadata={"artery.encoding": "i8", "artery.metric": "cosine"},
            ),
        ]
    )
    table = db.create_table("t", [{"id": 1, "vector": [1.0, 2.0]}], schema=schema)
    table.alter_columns({"path": "vector", "data_type": pa.list_(pa.float16(), 2)})
    assert table.schema.field("vector").metadata[b"artery.encoding"] == b"f16"
    table.alter_columns({"path": "vector", "data_type": pa.list_(pa.float32(), 2)})
    metadata = table.schema.field("vector").metadata
    assert metadata[b"artery.encoding"] == b"f32"
    assert metadata[b"artery.metric"] == b"cosine"


def test_stored_schema_and_infer_preserve_table_metadata():
    schema = pa.schema([pa.field("id", pa.int64())], metadata={b"custom": b"value"})
    assert _arrow.stored_schema(schema).metadata == {b"custom": b"value"}
    table = pa.table({"id": pa.array([1], pa.int64())}, schema=schema)
    assert _arrow._infer(table).schema.metadata == {b"custom": b"value"}
    assert _arrow.to_table([{"id": 1}], schema).schema.metadata == {b"custom": b"value"}


def test_embed_data_merges_metadata_checks_length_and_aligns_nulls():
    registry = get_registry()
    alias = "regression_metadata_embed"
    calls = []

    class FakeEmbedding(TextEmbeddingFunction):
        dim: int = 2

        def ndims(self):
            return self.dim

        def generate_embeddings(self, texts):
            calls.append(list(texts))
            return [[float(len(text)), 1.0] for text in texts]

    registry.register(alias)(FakeEmbedding)
    function = registry.get(alias).create(dim=2)
    configs = registry.get_table_metadata(
        [EmbeddingFunctionConfig(vector_column="vector", source_column="text", function=function)]
    )
    schema = pa.schema(
        [pa.field("text", pa.string()), pa.field("vector", pa.list_(pa.float32(), 2))],
        metadata={**configs, b"user": b"keep"},
    )
    data = pa.table({"text": pa.array(["ab", None, "c"], pa.string())}, metadata={b"data": b"keep"})
    result = _arrow.embed_data(data, schema)
    assert result["vector"].to_pylist() == [[2.0, 1.0], None, [1.0, 1.0]]
    assert result.schema.metadata[b"user"] == b"keep"
    assert result.schema.metadata[b"data"] == b"keep"
    assert result.schema.metadata[b"embedding_functions"] == configs["embedding_functions"]
    assert calls == [["ab", "c"]]

    class ShortEmbedding(TextEmbeddingFunction):
        dim: int = 2

        def ndims(self):
            return self.dim

        def generate_embeddings(self, texts):
            return [[1.0, 2.0]]

    short_alias = "regression_short_embed"
    registry.register(short_alias)(ShortEmbedding)
    short_function = registry.get(short_alias).create(dim=2)
    short_configs = registry.get_table_metadata(
        [EmbeddingFunctionConfig(vector_column="vector", source_column="text", function=short_function)]
    )
    short_schema = pa.schema(
        [pa.field("text", pa.string()), pa.field("vector", pa.list_(pa.float32(), 2))],
        metadata=short_configs,
    )
    with pytest.raises(InvalidInputError):
        _arrow.embed_data(pa.table({"text": ["a", "b"]}), short_schema)


def test_take_result_checks_trap_and_rejects_missing_data(monkeypatch):
    class FakeLib:
        def __init__(self, trap):
            self.trap = trap
            self.freed = 0

        def artery_result_data(self, result, size):
            ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t))[0] = 5
            return None

        def blood_last_trap_code(self):
            return self.trap

        def blood_last_trap_msg(self):
            return b"boom"

        def artery_result_free(self, result):
            self.freed += 1

    lib = FakeLib(0)
    monkeypatch.setattr(_native, "library", lambda: lib)
    with pytest.raises(ArteryError):
        _native.take_result(7)
    assert lib.freed == 1

    trapped = FakeLib(9)
    monkeypatch.setattr(_native, "library", lambda: trapped)
    with pytest.raises(ArteryError, match="internal error"):
        _native.take_result(8)
    assert trapped.freed == 1


def test_read_checks_traps_after_result_calls():
    class DataTrap:
        def artery_result_data(self, result, size):
            return 0

        def blood_last_trap_code(self):
            return 4

        def blood_last_trap_msg(self):
            return b"data trap"

        def artery_result_free(self, result):
            pass

    with pytest.raises(ArteryError, match="internal error"):
        _native._read(DataTrap(), 1, False)

    sink = pa.BufferOutputStream()
    schema = pa.schema([pa.field("id", pa.int64())])
    with pa.ipc.new_stream(sink, schema) as writer:
        writer.write_table(pa.table({"id": pa.array([], pa.int64())}))
    raw = sink.getvalue().to_pybytes()
    buffer = ctypes.create_string_buffer(raw)

    class ArrayTrap:
        def __init__(self):
            self.trap = 0

        def artery_result_data(self, result, size):
            return ctypes.addressof(buffer)

        def artery_result_array(self, result, places, count, out):
            self.trap = 6
            return 0

        def blood_last_trap_code(self):
            return self.trap

        def blood_last_trap_msg(self):
            return b"array trap"

        def artery_result_free(self, result):
            pass

    with pytest.raises(ArteryError, match="internal error"):
        _native._read(ArrayTrap(), 1, False)


def test_table_names_rejects_negative_limit(tmp_path):
    db = arterydb.connect(tmp_path)
    db.create_table("a", [{"id": 1}])
    assert db.table_names(limit=1) == ["a"]
    with pytest.raises(ValueError, match="limit"):
        db.table_names(limit=-1)


def test_async_connection_close_releases_handle(tmp_path):
    async def run():
        connection = await arterydb.connect_async(tmp_path)
        await connection.create_table("t", [{"id": 1}])
        connection.close()
        connection.close()
        assert connection._db._db._raw == 0
        assert not connection._db._db._finalizer.alive

    asyncio.run(run())


def test_async_search_offloads_vector_conversion(tmp_path, monkeypatch):
    threads = []
    real_query_vector = _arrow.query_vector

    def tracking_query_vector(value):
        threads.append(threading.current_thread())
        time.sleep(0.02)
        return real_query_vector(value)

    monkeypatch.setattr(_arrow, "query_vector", tracking_query_vector)

    async def run():
        connection = await arterydb.connect_async(tmp_path)
        table = await connection.create_table("t", [{"id": 1, "vector": [1.0, 2.0]}])
        query = await table.search([1.0, 2.0])
        assert await query.limit(1).to_list()

    main = threading.main_thread()
    asyncio.run(run())
    assert threads
    assert all(thread is not main for thread in threads)
