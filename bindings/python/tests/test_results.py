"""How results reach Python: read by many threads in turn, and for a list of vectors all at once."""

import ctypes
import decimal
import gc
import json
import os
import signal
import subprocess
import sys
import threading
import time
from array import array
from concurrent.futures import ThreadPoolExecutor

import pyarrow as pa
import pyarrow.compute as pc
import pytest

import arterydb
from arterydb import _native
from arterydb.exceptions import DimensionError, FilterError, InvalidInputError


def _wide_rows(n):
    """Every kind of layout a result can have, with nulls, empty values and columns within columns."""
    step = range(n)
    some = [i % 3 != 1 for i in step]
    return pa.table(
        {
            "id": pa.array(step, pa.int64()),
            "small": pa.array([i % 100 if ok else None for i, ok in zip(step, some)], pa.int8()),
            "flag": pa.array([i % 2 == 0 if ok else None for i, ok in zip(step, some)]),
            "text": pa.array(["ä" * (i % 5) if ok else None for i, ok in zip(step, some)]),
            "raw": pa.array([bytes([i % 256]) * (i % 4) for i in step], pa.binary()),
            "code": pa.array([b"%04d" % i if ok else None for i, ok in zip(step, some)], pa.binary(4)),
            "day": pa.array([i if ok else None for i, ok in zip(step, some)], pa.date32()),
            "price": pa.array([decimal.Decimal(i) / 100 for i in step], pa.decimal128(12, 2)),
            "none": pa.nulls(n),
            "place": pa.array(
                [{"city": "x" * (i % 3), "tags": [str(i)] * (i % 3)} if ok else None for i, ok in zip(step, some)],
                pa.struct([("city", pa.string()), ("tags", pa.list_(pa.string()))]),
            ),
            "lists": pa.array([[[i], []] if ok else None for i, ok in zip(step, some)], pa.list_(pa.list_(pa.int32()))),
            "pair": pa.array([[str(i), None] if ok else None for i, ok in zip(step, some)], pa.list_(pa.string(), 2)),
            "vector": pa.array([[float(i), 1.0] for i in step], pa.list_(pa.float32(), 2)),
        }
    )


def _table(db, n):
    rows = _wide_rows(n)
    return db.create_table("t", rows, schema=rows.schema)


def test_results_are_the_same_whichever_way_they_are_read(tmp_path):
    rows = _wide_rows(500)
    table = _table(arterydb.connect(tmp_path), 500)
    for limit, where in ((500, None), (7, None), (10, "id < 0"), (1, "id = 1")):
        query = json.dumps({"limit": limit} | ({"filter": where} if where else {})).encode()
        vector = array("f", [0.0, 1.0])
        with table._shared.use() as raw:
            result = _native.call_out("artery_table_search_vector", raw, query, len(query), *vector.buffer_info())
        streamed = _native.take_table(result)
        for row_id in (False, True):
            search = table.search([0.0, 1.0]).limit(limit).with_row_id(row_id)
            found = (search.where(where) if where else search).to_arrow()
            found.validate(full=True)
            names = [*rows.column_names, "_distance"] + ["_rowid"] * row_id
            assert found.column_names == names
            assert found.equals(streamed.select(names), check_metadata=True)
    everything = table.search().to_arrow()
    everything.validate(full=True)
    assert everything.to_pylist() == rows.to_pylist()


def test_a_result_outlives_its_table_and_can_be_taken_apart(tmp_path):
    db = arterydb.connect(tmp_path)
    table = _table(db, 50)
    found = table.search([0.0, 1.0]).limit(50).to_arrow()
    expected = found.to_pylist()
    db.drop_table("t")
    columns = {name: found.column(name).combine_chunks() for name in found.column_names}
    tags = columns["place"].field("tags")
    del table, found
    gc.collect()
    assert [dict(zip(columns, row)) for row in zip(*(c.to_pylist() for c in columns.values()))] == expected
    del columns
    gc.collect()
    tags.validate(full=True)


LEAKS = """
import resource, sys, arterydb
table = arterydb.connect(sys.argv[1]).open_table("t")
def most_memory(searches):
    for _ in range(searches):
        assert len(table.search([0.0, 1.0]).select(["text", "lists"]).limit(2000).to_arrow()) == 2000
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
before = most_memory(100)
grown = most_memory(1000) - before
assert grown < 20_000_000, grown  # one result has over 80 KB
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs resource")
def test_reading_results_does_not_leak(tmp_path):
    _table(arterydb.connect(tmp_path), 2000)
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    subprocess.run([sys.executable, "-c", LEAKS, tmp_path], env=environment, check=True, timeout=60)


def test_a_list_of_vectors_finds_what_each_alone_does(tmp_path):
    table = _table(arterydb.connect(tmp_path), 300)
    vectors = [[float(i * 7 % 300), 1.0] for i in range(45)]

    def compare(make):
        found = make(table.search(vectors)).to_arrow()
        found.validate(full=True)
        assert found.schema.names[0] == "query_index" and found.schema.field(0).type == pa.int32()
        for i, vector in enumerate(vectors):
            alone = make(table.search(vector)).to_arrow()
            part = found.filter(pc.equal(found["query_index"], i)).drop_columns("query_index")
            assert part.to_pylist() == alone.to_pylist() and part.column_names == alone.column_names

    compare(lambda q: q.limit(3))
    compare(lambda q: q.limit(3).offset(2).with_row_id())
    compare(lambda q: q.limit(4).select(["text"]).with_row_id().where("id < 100"))
    compare(lambda q: q.limit(4).where("id < 2"))
    compare(lambda q: q.limit(4).where("id < 0"))
    compare(lambda q: q.limit(20).distance_range(0.5, 30.0))
    with pytest.raises(DimensionError):
        table.search([[1.0], [2.0]]).to_arrow()
    with pytest.raises(DimensionError):
        table.search([[1.0, 2.0], [2.0]]).to_arrow()
    with pytest.raises(FilterError):
        table.search(vectors).where("nothing here").to_arrow()
    bad = [*vectors[:-1], [float("nan"), 1.0]]
    with pytest.raises(InvalidInputError):
        table.search(bad).to_arrow()


def test_more_threads_than_cores_all_get_their_searches(tmp_path):
    table = _table(arterydb.connect(tmp_path), 1000)
    counts = [0] * 40
    stop = time.monotonic() + 2

    def search(i):
        while time.monotonic() < stop:
            wanted = (i * 31 + counts[i]) % 1000
            assert table.search([float(wanted), 1.0]).limit(1).to_list()[0]["id"] == wanted
            if i % 4 == 0:
                with pytest.raises(FilterError):
                    table.search([0.0, 1.0]).where("(").to_arrow()
            counts[i] += 1

    with ThreadPoolExecutor(40) as pool:
        list(pool.map(search, range(40)))
    assert min(counts) > 0


def test_a_turn_never_ended_holds_nobody_up(tmp_path):
    """As when a thread is interrupted right after its search."""
    table = _table(arterydb.connect(tmp_path), 10)

    def search_and_stop():
        out = ctypes.c_uint64()
        with table._shared.use() as raw:
            vector = array("f", [0.0, 1.0])
            _native.library().artery_table_search_turn(raw, b"{}", 2, *vector.buffer_info(), ctypes.byref(out))
        _native.library().artery_result_free(out.value)

    threads = [threading.Thread(target=search_and_stop) for _ in range(300)]
    start = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(table.search([0.0, 1.0]).to_arrow()) == 10
    assert time.monotonic() - start < 10


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_child_forked_while_threads_search_can_search(tmp_path):
    table = _table(arterydb.connect(tmp_path), 1000)
    vectors = [[float(i), 1.0] for i in range(50)]
    done = threading.Event()

    def search():
        while not done.is_set():
            table.search([5.0, 1.0]).limit(3).to_arrow()
            table.search(vectors).limit(1).to_arrow()

    threads = [threading.Thread(target=search) for _ in range(12)]
    for thread in threads:
        thread.start()
    try:
        for _ in range(15):
            child = os.fork()
            if child == 0:
                signal.alarm(20)
                with ThreadPoolExecutor(12) as pool:
                    found = list(pool.map(lambda i: table.search([float(i), 1.0]).limit(1).to_list()[0]["id"], range(60)))
                many = table.search(vectors).limit(1).to_arrow()["id"].to_pylist()
                os._exit(0 if found == list(range(60)) and many == list(range(50)) else 1)
            assert os.waitpid(child, 0)[1] == 0
    finally:
        done.set()
        for thread in threads:
            thread.join()


INTERRUPTED = """
import os, signal, sys, threading, time, arterydb
table = arterydb.connect(sys.argv[1]).open_table("t")
stop = time.monotonic() + 3
def search():
    while time.monotonic() < stop:
        table.search([1.0, 1.0]).limit(3).to_arrow()
threads = [threading.Thread(target=search) for _ in range(8)]
[thread.start() for thread in threads]
def stop_the_search(number, frame):
    if "arterydb" in frame.f_code.co_filename:
        raise KeyboardInterrupt
signal.signal(signal.SIGINT, stop_the_search)
def interrupt():
    while time.monotonic() < stop - 0.5:
        time.sleep(0.003)
        os.kill(os.getpid(), signal.SIGINT)
interrupter = threading.Thread(target=interrupt)
interrupter.start()
seen = 0
while interrupter.is_alive():
    try:
        table.search([1.0, 1.0]).limit(3).to_arrow()
    except KeyboardInterrupt:
        seen += 1
[thread.join() for thread in threads]
assert seen > 20 and len(table.search([1.0, 1.0]).limit(3).to_arrow()) == 3
start = time.monotonic()
for _ in range(100): table.search([1.0, 1.0]).limit(3).to_arrow()
assert time.monotonic() - start < 2
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs signals")
def test_searches_go_on_after_an_interrupt(tmp_path):
    _table(arterydb.connect(tmp_path), 1000)
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    subprocess.run([sys.executable, "-c", INTERRUPTED, tmp_path], env=environment, check=True, timeout=60)


def test_bad_arguments_are_refused(tmp_path):
    table = _table(arterydb.connect(tmp_path), 10)
    vectors = array("f", [0.0, 1.0, 2.0])
    with table._shared.use() as raw:
        for dim in (0, 2, 5, 2**63):
            with pytest.raises(InvalidInputError):
                _native.call_out("artery_table_search_many", raw, b"{}", 2, *vectors.buffer_info(), dim)
        result = _native.call_out("artery_table_search_turn", raw, b"{}", 2, None, 0)
        schema = _native.call_out("artery_table_schema", raw)
    _native.library().artery_end_turn()
    _native.library().artery_end_turn()
    out = (ctypes.c_uint64 * 10)()
    for handle, places in ((result, [99]), (result, [1, 1]), (schema, [0])):
        columns = array("I", places).tobytes()
        with pytest.raises(InvalidInputError):
            _native.call("artery_result_array", handle, columns, len(columns), ctypes.addressof(out))
    for handle in (result, schema):
        _native.library().artery_result_free(handle)
    with pytest.raises(arterydb.exceptions.ArteryError, match="handle"):
        _native.call("artery_result_array", result, b"", 0, ctypes.addressof(out))
    assert not any(out)
