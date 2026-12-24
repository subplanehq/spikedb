"""One table used by many threads, and by processes that were forked while it was open."""

import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pyarrow as pa
import pytest

import arterydb
from arterydb import _handles, _native

BATCH = 5


def batch(writer: int, number: int) -> list[dict]:
    """Rows that say which `add` they came from, so half of one can be told from all of it."""
    return [
        {"id": writer * 1_000_000 + number * BATCH + i, "batch": writer * 1000 + number,
         "vector": [float(writer), float(number), float(i), 1.0], "text": f"writer {writer} shared"}
        for i in range(BATCH)
    ]


def ids(table) -> list[int]:
    return sorted(row["id"] for row in table.search().select(["id"]).to_list())


def in_child(work) -> list:
    """What `work` returns in a forked child, or the exception it raised."""
    context = multiprocessing.get_context("fork")
    ours, theirs = context.Pipe(duplex=False)

    def run():
        try:
            theirs.send(work())
        except Exception as error:
            theirs.send(f"{type(error).__name__}: {error}")

    child = context.Process(target=run)
    child.start()
    try:
        assert ours.poll(30), "the child hung"
        return ours.recv()
    finally:
        child.kill()
        child.join()


needs_fork = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
quiet_fork = pytest.mark.filterwarnings("ignore:.*use of fork.*:DeprecationWarning")


@needs_fork
@quiet_fork
def test_a_forked_child_cannot_write_over_its_parents_rows(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    for work in (lambda: table.add(batch(1, 0)), lambda: table.delete("true"), table.optimize, table.count_rows):
        assert "LockedError" in in_child(work)  # the child opened it itself, and the parent has it
    table.add(batch(2, 0))
    table.close()
    want = sorted(row["id"] for row in batch(0, 0) + batch(2, 0))
    assert ids(db.open_table("t")) == want


@needs_fork
@quiet_fork
def test_a_forked_child_reopens_a_table_its_parent_closed(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))

    def add_once_free():
        for _ in range(200):
            try:
                table.add(batch(1, 0))
                return table.count_rows()
            except arterydb.exceptions.LockedError:
                time.sleep(0.05)

    context = multiprocessing.get_context("fork")
    ours, theirs = context.Pipe(duplex=False)
    child = context.Process(target=lambda: theirs.send(add_once_free()))
    child.start()
    table.close()
    assert ours.poll(30) and ours.recv() == 2 * BATCH
    child.join()
    assert table.count_rows() == 2 * BATCH


@needs_fork
@quiet_fork
def test_forking_while_other_threads_hold_locks_does_not_hang_the_child(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    with table._shared._table.lock, table._db._db.lock:
        assert "LockedError" in in_child(table.count_rows)
        assert in_child(lambda: arterydb.connect(tmp_path).create_table("u", batch(0, 0)).count_rows()) == BATCH


def test_overwrites_at_once_leave_one_whole_table(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    writing = threading.Event()
    writing.set()

    def overwrite(writer: int):
        for number in range(30):
            db.create_table("t", batch(writer, number), mode="overwrite")

    def read():
        while writing.is_set():
            assert table.count_rows() == BATCH

    with ThreadPoolExecutor(5) as pool:
        readers = [pool.submit(read) for _ in range(2)]
        try:
            for job in [pool.submit(overwrite, writer) for writer in range(1, 4)]:
                job.result()
        finally:
            writing.clear()
        for job in readers:
            job.result()


def test_closed_tables_leave_nothing_behind(tmp_path):
    db = arterydb.connect(tmp_path)
    for number in range(20):
        db.create_table(f"t{number}", batch(0, 0))
        db.drop_table(f"t{number}")
        db.create_table(f"u{number}", batch(0, 0)).close()
    assert not [key for key in _handles._closing if key[0] == db._db.path]


@needs_fork
@quiet_fork
def test_a_write_that_ran_out_of_memory_is_an_error(tmp_path):
    resource = pytest.importorskip("resource")
    db = arterydb.connect(tmp_path)
    rows = pa.table({"id": pa.array(range(200_000)), "text": pa.array(["some text " * 20] * 200_000)})
    table = db.create_table("t", schema=rows.schema)
    table.close()

    def add_with_little_memory():
        buffer, arguments = _native.rows(rows)
        with table._shared.use() as raw:
            used = int(open("/proc/self/statm").read().split()[0]) * resource.getpagesize()
            resource.setrlimit(resource.RLIMIT_AS, (used + 8_000_000, resource.RLIM_INFINITY))
            try:
                _native.call("artery_table_add", raw, *arguments)
            finally:
                resource.setrlimit(resource.RLIMIT_AS, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
        return "reported success"

    if not os.path.exists("/proc/self/statm"):
        pytest.skip("needs /proc")
    assert "ArteryError: artery_table_add stopped" in in_child(add_with_little_memory)


@needs_fork
@quiet_fork
def test_closing_frees_the_table_while_a_forked_child_lives(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    context = multiprocessing.get_context("fork")
    done = context.Event()
    child = context.Process(target=done.wait)
    child.start()
    try:
        table.close()
        assert db.open_table("t").count_rows() == BATCH
    finally:
        done.set()
        child.join()


@needs_fork
@quiet_fork
def test_closing_in_a_forked_child_leaves_the_parents_lock(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))

    def close_and_reopen():
        table.close()
        return arterydb.connect(tmp_path).open_table("t").count_rows()

    assert "LockedError" in in_child(close_and_reopen)
    table.add(batch(1, 0))
    assert table.count_rows() == 2 * BATCH


def test_threads_never_see_part_of_an_add_or_lose_one(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    writers, adds = 3, 40
    writing = threading.Event()
    writing.set()

    def write(writer: int):
        for number in range(adds):
            table.add(batch(writer, number))
            if number % 4 == 3:
                assert table.delete(f"batch = {writer * 1000 + number - 1}").num_deleted_rows == BATCH

    def read(reader: int) -> int:
        reads = 0
        while writing.is_set() or reads == 0:
            seen: dict[int, int] = {}
            for row in table.search().select(["batch"]).limit(100_000).to_list():
                seen[row["batch"]] = seen.get(row["batch"], 0) + 1
            assert set(seen.values()) == {BATCH}
            hit = table.search([0.0, 0.0, float(reader), 1.0]).limit(1).to_list()[0]
            assert hit["id"] == reader and hit["_distance"] == 0
            assert table.search("shared").limit(3).to_arrow().num_rows == 3
            reads += 1
        return reads

    def optimize():
        while writing.is_set():
            table.optimize()

    with ThreadPoolExecutor(8) as pool:
        others = [pool.submit(read, reader) for reader in range(3)] + [pool.submit(optimize)]
        try:
            for job in [pool.submit(write, writer) for writer in range(1, writers + 1)]:
                job.result()
        finally:
            writing.clear()
        for job in others:
            job.result()

    kept = [(0, 0)] + [(w, n) for w in range(1, writers + 1) for n in range(adds) if n % 4 != 2]
    want = sorted(row["id"] for w, n in kept for row in batch(w, n))
    assert ids(table) == want
    table.close()
    assert ids(db.open_table("t")) == want


def test_threads_can_open_and_close_one_table_at_once(tmp_path):
    arterydb.connect(tmp_path).create_table("t", batch(0, 0)).close()

    def use(worker: int):
        for number in range(100):
            table = arterydb.connect(tmp_path).open_table("t")
            if worker == 0:
                table.add(batch(1, number))
            elif worker == 1:
                table.close()
            else:
                assert table.count_rows() % BATCH == 0
            del table

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(use, range(4)))
    assert arterydb.connect(tmp_path).open_table("t").count_rows() == 101 * BATCH
