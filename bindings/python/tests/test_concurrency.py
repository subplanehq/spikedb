"""One table used by many threads, and by processes that were forked while it was open."""

import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import arterydb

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
        assert "forked" in in_child(work)
    table.add(batch(2, 0))
    table.close()
    want = sorted(row["id"] for row in batch(0, 0) + batch(2, 0))
    assert ids(db.open_table("t")) == want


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
