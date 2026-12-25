"""Tables that run `optimize` by themselves."""

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import arterydb
import numpy as np
import pyarrow as pa
import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="tables are not shared on Windows")

DIM = 16
ENOUGH = 10_000


def rows(first: int, n: int, dim: int = DIM) -> pa.Table:
    vectors = np.random.default_rng(first).normal(size=n * dim).astype("float32")
    return pa.table({"id": np.arange(first, first + n), "vector": pa.FixedSizeListArray.from_arrays(vectors, dim)})


def segments(uri: Path) -> list[str]:
    return sorted(f.name for f in (uri / "t.artery").glob("seg-*"))


def wait_for(what, seconds: float = 60) -> None:
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "nothing happened"
        time.sleep(0.02)


def ids(table) -> list[int]:
    return sorted(table.search().select(["id"]).to_arrow()["id"].to_pylist())


def test_enough_new_rows_are_indexed_without_being_asked(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", rows(0, 100))
    table.add(rows(100, ENOUGH - 200))
    time.sleep(0.3)
    assert not segments(tmp_path)
    table.add(rows(ENOUGH - 100, 100))
    wait_for(lambda: segments(tmp_path))
    assert ids(table) == list(range(ENOUGH))
    query = rows(0, 1)["vector"][0].as_py()
    assert table.search(query).limit(1).to_list()[0]["id"] == 0


@pytest.mark.parametrize("how", ["create", "open"])
def test_a_table_that_starts_out_large_is_too(tmp_path, how):
    db = arterydb.connect(tmp_path, auto_optimize=how == "create")
    table = db.create_table("t", rows(0, ENOUGH))
    if how == "open":
        table.close()
        table = arterydb.connect(tmp_path).open_table("t")
    wait_for(lambda: segments(tmp_path))
    assert len(table) == ENOUGH


def test_it_can_be_turned_off(tmp_path):
    db = arterydb.connect(tmp_path, auto_optimize=False)
    table = db.create_table("t", rows(0, ENOUGH))
    table.add(rows(ENOUGH, ENOUGH))
    time.sleep(1.5)
    assert not segments(tmp_path)
    assert table.version == 2


def test_writes_go_on_meanwhile(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", rows(0, 10))
    want = set(range(10))
    for i in range(60):
        first = 10 + i * 1000
        table.add(rows(first, 1000))
        table.delete(f"id >= {first} AND id < {first + 100}")
        want |= set(range(first + 100, first + 1000))
        if i % 20 == 0:
            assert len(table) == len(want)
    # The last ones came while a segment was built, and are not forgotten either.
    wait_for(lambda: sum(f.stat().st_size for f in (tmp_path / "t.artery").glob("wal-*.log")) >= 0 and segments(tmp_path))
    assert ids(table) == sorted(want)
    table.close()
    assert ids(arterydb.connect(tmp_path).open_table("t")) == sorted(want)


def test_closing_does_not_wait_for_it_and_nothing_is_written_after(tmp_path):
    for _ in range(3):
        table = arterydb.connect(tmp_path / "db").create_table("t", rows(0, 40_000, 64))
        time.sleep(0.2)
        start = time.monotonic()
        table.close()
        assert time.monotonic() - start < 1
        shutil.rmtree(tmp_path / "db")
    time.sleep(1)
    assert not (tmp_path / "db").exists()


def test_a_table_can_be_dropped_or_replaced_meanwhile(tmp_path):
    db = arterydb.connect(tmp_path)
    db.create_table("t", rows(0, 30_000))
    db.drop_table("t")
    assert db.table_names() == []
    db.create_table("t", rows(0, 30_000))
    table = db.create_table("t", rows(50_000, 5), mode="overwrite")
    time.sleep(1)
    assert ids(table) == list(range(50_000, 50_005))


def test_asking_for_it_as_well_does_no_harm(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", rows(0, 20_000))
    table.optimize()
    assert len(segments(tmp_path)) >= 1
    table.create_index(metric="cosine")
    assert ids(table) == list(range(20_000))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.filterwarnings("ignore:.*fork.*:DeprecationWarning")
def test_a_child_forked_meanwhile_has_its_own(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", rows(0, 30_000))
    child = os.fork()
    if child == 0:
        try:
            other = arterydb.connect(tmp_path).open_table("t")
            other.add(rows(30_000, 100))
            os._exit(0 if len(other) == 30_100 else 1)
        except BaseException:
            os._exit(2)
    assert os.waitpid(child, 0)[1] == 0
    wait_for(lambda: segments(tmp_path))
    assert ids(table) == list(range(30_100))


@pytest.mark.parametrize("end", ["", "sys.exit(3)", "os.kill(os.getpid(), 9)"])
def test_a_program_can_end_meanwhile(tmp_path, end):
    code = f"""
import os, sys, time
sys.path[:0] = {sys.path!r}
from test_auto_optimize import *
t = arterydb.connect({str(tmp_path)!r}).create_table("t", rows(0, 40_000, 64))
time.sleep(0.1)
{end}
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONPATH": str(Path(__file__).parent)})
    assert done.returncode == {"": 0, "sys.exit(3)": 3}.get(end, -signal.SIGKILL), done.stderr
    assert len(arterydb.connect(tmp_path, auto_optimize=False).open_table("t")) == 40_000


def test_signals_still_reach_the_main_thread(tmp_path):
    arterydb.connect(tmp_path).create_table("t", rows(0, 40_000, 64))
    seen = []
    before = signal.signal(signal.SIGUSR1, lambda *_: seen.append(threading.current_thread()))
    try:
        for _ in range(20):
            os.kill(os.getpid(), signal.SIGUSR1)
            time.sleep(0.01)
    finally:
        signal.signal(signal.SIGUSR1, before)
    assert seen and set(seen) == {threading.main_thread()}


def test_optimize_does_not_wait_for_the_slow_kind(tmp_path):
    """The one in the background has one core. With a call waiting it gets them all."""
    table = arterydb.connect(tmp_path).create_table("t", rows(0, 20_000, 128))
    table.optimize()
    assert len(segments(tmp_path)) == 1
    assert ids(table) == list(range(20_000))


def test_cleaning_up_does_not_wait_for_a_build(tmp_path):
    table = arterydb.connect(tmp_path).create_table("t", rows(0, 40_000, 128))
    took = []
    while not segments(tmp_path):
        start = time.monotonic()
        table.cleanup_old_versions(timedelta(0))
        took.append(time.monotonic() - start)
        time.sleep(0.05)
    assert len(took) > 5 and sorted(took)[len(took) // 2] < 0.2
    assert ids(table) == list(range(40_000))


SAMPLE = Path(__file__).parents[3] / "pkg" / "engine" / "samples" / "versions-2"  # its versions have long expired


@pytest.mark.parametrize("large", [False, True])
def test_only_a_write_removes_old_versions(tmp_path, large):
    """Whoever opens a table may have come for one of them, also if there is reason to optimize it."""
    uri = shutil.copytree(SAMPLE, tmp_path / "db")
    name = arterydb.connect(uri).table_names()[0]
    if large:
        table = arterydb.connect(uri, auto_optimize=False).open_table(name)
        rows = table.to_arrow()
        table.add(pa.concat_tables([rows] * (ENOUGH // len(rows) + 1)))
        table.close()
    table = arterydb.connect(uri).open_table(name)
    before = [v["version"] for v in table.list_versions()]
    assert len(before) > 3
    newest = table.version
    if large:
        wait_for(lambda: table.version > newest)
    table.search().limit(1).to_list()
    time.sleep(1)
    assert [v["version"] for v in table.list_versions()][: len(before)] == before
    table.checkout(before[0])
    assert table.count_rows() > 0
    table.checkout_latest()
    table.add(table.search().limit(1).to_arrow())
    wait_for(lambda: before[0] not in [v["version"] for v in table.list_versions()])
