"""One table used by many threads and processes, some of them forked while it was open."""

import multiprocessing
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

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


def write_and_optimize(path, writer: int, adds: int):
    table = arterydb.connect(path).open_table("t")
    for number in range(adds):
        table.add(batch(writer, number))
        if number % 3 == 2:
            assert table.delete(f"batch = {writer * 1000 + number}").num_deleted_rows == BATCH
        if number % 10 == writer:
            table.optimize()


@pytest.mark.skipif(sys.platform == "win32", reason="one process at a time there")
def test_processes_write_and_read_one_table(tmp_path):
    adds, writers = 30, (1, 2, 3)
    table = arterydb.connect(tmp_path).create_table("t", batch(0, 0))
    context = multiprocessing.get_context("spawn")
    children = [context.Process(target=write_and_optimize, args=(tmp_path, w, adds)) for w in writers]
    for child in children:
        child.start()
    while any(child.is_alive() for child in children):
        seen: dict[int, int] = {}
        for row in table.search().select(["batch"]).limit(100_000).to_list():
            seen[row["batch"]] = seen.get(row["batch"], 0) + 1
        assert set(seen.values()) == {BATCH}
    assert [child.exitcode for child in children] == [0, 0, 0]
    kept = [(0, 0)] + [(w, n) for w in writers for n in range(adds) if n % 3 != 2]
    assert ids(table) == sorted(row["id"] for w, n in kept for row in batch(w, n))


def overwrite(path, writer: int, times: int):
    db = arterydb.connect(path)
    for number in range(1, times + 1):
        rows = [{**row, "extra": "new column"} for row in batch(writer, number)] if number % 3 == 0 else batch(writer, number)
        db.create_table("t", rows, mode="overwrite")


def drop_and_create(path, writer: int, times: int):
    db = arterydb.connect(path)
    for number in range(times):
        db.drop_table("t", ignore_missing=True)
        try:
            table = db.create_table("t", batch(writer, number))
            table.optimize()
            assert table.count_rows() == BATCH
        except (arterydb.exceptions.AlreadyExistsError, arterydb.exceptions.NotFoundError):
            pass


@pytest.mark.skipif(sys.platform == "win32", reason="one process at a time there")
def test_a_table_other_processes_overwrite_is_always_there_and_whole(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", batch(0, 0))
    context = multiprocessing.get_context("spawn")
    children = [context.Process(target=overwrite, args=(tmp_path, w, 60)) for w in (1, 2)]
    for child in children:
        child.start()

    def busy() -> bool:
        return any(child.is_alive() for child in children)

    def read():
        newest = {0: 0, 1: 0, 2: 0}
        while busy():
            rows = table.search().select(["id", "batch"]).limit(1000).to_list()
            made = {row["batch"] for row in rows if row["batch"] >= 0}
            assert len(made) == 1 and sum(row["batch"] >= 0 for row in rows) == BATCH
            writer, number = divmod(made.pop(), 1000)
            assert number >= newest[writer]
            newest[writer] = number
            assert len(table.search([1.0, 1.0, 1.0, 1.0]).limit(3).to_list()) == 3

    def write():
        while busy():
            try:
                table.add([{"id": -1, "batch": -1, "vector": [0.0] * 4, "text": "shared"}])
            except arterydb.exceptions.InvalidInputError as error:
                assert "extra" in str(error)
            table.optimize()

    with ThreadPoolExecutor(3) as pool:
        for job in [pool.submit(read), pool.submit(read), pool.submit(write)]:
            job.result()
    assert [child.exitcode for child in children] == [0, 0]
    assert sum(number >= 0 for number in ids(table)) == BATCH


@pytest.mark.skipif(sys.platform == "win32", reason="one process at a time there")
def test_processes_can_drop_and_create_one_table_at_once(tmp_path):
    context = multiprocessing.get_context("spawn")
    children = [context.Process(target=drop_and_create, args=(tmp_path, w, 60)) for w in (1, 2, 3)]
    for child in children:
        child.start()
    for child in children:
        child.join(60)
    assert [child.exitcode for child in children] == [0, 0, 0]
    db = arterydb.connect(tmp_path)
    db.create_table("t", batch(4, 0), mode="overwrite")
    db.drop_table("t")
    assert os.listdir(tmp_path) == []


needs_fork = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
quiet_fork = pytest.mark.filterwarnings("ignore:.*use of fork.*:DeprecationWarning")


@needs_fork
@quiet_fork
def test_a_forked_child_writes_beside_its_parent(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0) + batch(0, 1))

    def write():
        table.add(batch(1, 0))
        table.delete("batch = 0")
        table.optimize()
        return ids(table)

    assert in_child(write) == ids(table) == [row["id"] for row in batch(0, 1) + batch(1, 0)]
    table.add(batch(2, 0))
    table.close()
    assert ids(db.open_table("t")) == [row["id"] for row in batch(0, 1) + batch(1, 0) + batch(2, 0)]


@needs_fork
@quiet_fork
def test_a_forked_child_does_not_use_its_parents_connection(tmp_path):
    # A thread of the parent may have been using it at that moment, and then it stays in use.
    db = arterydb.connect(tmp_path)
    db.create_table("t", batch(0, 0))
    assert in_child(lambda: [db.table_names(), db.open_table("t").count_rows()]) == [["t"], BATCH]
    assert in_child(lambda: db._db.raw) != db._db.raw


@needs_fork
@quiet_fork
def test_forking_while_other_threads_are_busy_does_not_hang_the_child(tmp_path):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    with _handles._registry:
        assert in_child(table.count_rows) == BATCH
    busy = threading.Event()
    busy.set()

    def search():
        while busy.is_set():
            assert len(table.search([0.0, 0.0, 0.0, 1.0]).to_list()) == BATCH

    def reopen():
        while busy.is_set():
            db.open_table("t").close()

    def create_and_count(name: str) -> int:
        return arterydb.connect(tmp_path).create_table(name, batch(0, 0)).count_rows() + table.count_rows()

    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(search), pool.submit(search), pool.submit(reopen)]
        try:
            for number in range(30):
                assert in_child(lambda: create_and_count(f"u{number}")) == 2 * BATCH
        finally:
            busy.clear()
        for job in jobs:
            job.result()


@pytest.mark.skipif(sys.platform == "win32", reason="calls on a table take turns there")
def test_searches_go_on_during_optimize(tmp_path):
    rows = [{"id": i, "vector": [float(i * k % 101) for k in range(1, 33)]} for i in range(20_000)]
    table = arterydb.connect(tmp_path).create_table("t", rows)
    done, during = threading.Event(), 0

    def optimize():
        table.optimize()
        done.set()

    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(optimize)
        while not done.is_set():
            assert table.search(rows[7]["vector"]).limit(1).to_list()[0]["_distance"] == 0
            during += 1
        job.result()
    assert during > 10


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
    assert "ArteryError: the call ran out of memory" in in_child(add_with_little_memory)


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

    assert in_child(close_and_reopen) == BATCH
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


OUT_OF_MEMORY = """
import resource, sys
import numpy, pyarrow
import arterydb

def rows(first, count):
    vectors = pyarrow.array(numpy.zeros(count * 256, "f4"))
    return pyarrow.table({"id": numpy.arange(first, first + count),
                          "vector": pyarrow.FixedSizeListArray.from_arrays(vectors, 256)})

table = arterydb.connect(sys.argv[1]).open_table("t")
table.count_rows()
large, stopped, want = rows(0, 60_000), 0, 1
for spare in range(60, 400, 20):
    used = int(open("/proc/self/statm").read().split()[0]) * resource.getpagesize()
    resource.setrlimit(resource.RLIMIT_AS, (used + (spare << 20), -1))
    try:
        table.add(large)
        want += 60_000
    except (arterydb.exceptions.ArteryError, MemoryError):
        stopped += 1
    resource.setrlimit(resource.RLIMIT_AS, (-1, -1))
    assert table.count_rows() == want, (spare, want, table.count_rows())
    if want > 1:
        break
table.add(rows(0, 1))
assert stopped > 0 and table.count_rows() == want + 1
"""


@pytest.mark.skipif(not os.path.exists("/proc/self/statm"), reason="needs Linux")
def test_running_out_of_memory_is_an_error_and_frees_the_table(tmp_path):
    empty = [{"id": 0, "vector": [0.0] * 256}]
    table = arterydb.connect(tmp_path).create_table("t", empty)
    done = subprocess.run([sys.executable, "-c", OUT_OF_MEMORY, str(tmp_path)], timeout=60, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
    assert done.returncode == 0, done.stderr
    table.add(empty)


def test_overwriting_where_a_table_can_be_open_only_once(tmp_path, monkeypatch):
    db = arterydb.connect(tmp_path)
    table = db.create_table("t", batch(0, 0))
    call_out = _native.call_out

    def call_out_on_windows(name, *args):
        if name == "artery_replace_table" and not _handles._open[db._db.path, "t"].closed:
            raise arterydb.exceptions.LockedError("open already")
        return call_out(name, *args)

    monkeypatch.setattr(_native, "call_out", call_out_on_windows)
    new = db.create_table("t", batch(1, 0), mode="overwrite")
    assert ids(new) == ids(table) == [row["id"] for row in batch(1, 0)]


def write_and_go_back(path, writer: int):
    """Until killed. Every version has whole batches, those from a restore too."""
    table = arterydb.connect(path).open_table("t")
    number = 0
    while True:
        number += 1
        assert table.add(batch(writer, number)).version > 1
        if number % 3 == writer:
            table.delete(f"batch = {writer * 1000 + number - 1}")
        if number % 5 == writer:
            table.optimize(cleanup_older_than=timedelta(milliseconds=50 * writer))
        if number % 7 == writer:
            try:
                table.restore(table.list_versions()[-2]["version"])
            except (IndexError, arterydb.exceptions.NotFoundError):
                pass  # cleaned up by another one


@pytest.mark.skipif(sys.platform == "win32", reason="one process at a time there")
def test_processes_read_old_versions_that_others_make_and_clean_up(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", batch(0, 0))
    table.tags.create("first")
    context = multiprocessing.get_context("spawn")
    children = [context.Process(target=write_and_go_back, args=(tmp_path, w)) for w in (1, 2, 3)]
    for child in children:
        child.start()
    read, last, end = 0, 0, time.monotonic() + 8
    try:
        while time.monotonic() < end or read < 30:
            assert all(child.is_alive() for child in children)
            versions = [v["version"] for v in table.list_versions()]
            assert versions == sorted(set(versions)) and versions[0] == 1 and versions[-1] >= last
            last = versions[-1]
            for version in versions[-4:] + ["first"]:
                try:
                    table.checkout(version)
                except arterydb.exceptions.NotFoundError:
                    assert version != "first"
                    continue
                seen = Counter(i // BATCH for i in table.to_arrow()["id"].to_pylist())
                assert set(seen.values()) == {BATCH}, version
                read += 1
            assert seen == {0: BATCH}
            if len(children) == 3 and time.monotonic() > end - 4:
                children.pop().kill()  # The others go on.
    finally:
        for child in children:
            child.kill()
            child.join()
    table.checkout_latest()
    table.verify()
    table.optimize(cleanup_older_than=timedelta(0))
    assert [v["version"] for v in table.list_versions()] == [1, table.version]
    kept = {p.name.split("-")[0] for p in (tmp_path / "t.artery").iterdir()}
    assert kept <= {"CURRENT", "LOCK", "MANIFEST", "wal", "seg"} and len(list((tmp_path / "t.artery").glob("wal-*.log"))) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="there is no fork")
def test_an_old_version_is_checked_out_in_a_forked_child_too(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", batch(0, 0))
    table.add(batch(1, 0))
    table.checkout(1)
    assert in_child(lambda: (table.version, len(ids(table)))) == (1, BATCH)
    table.close()
    assert (table.version, len(ids(table))) == (1, BATCH)
