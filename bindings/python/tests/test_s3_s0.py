"""Live S3 tests against the local `s0` server: parity with LanceDB, concurrent writers,
crash/restart recovery, cache timing, `file://` URIs and migration to `s3://`."""

from __future__ import annotations

import multiprocessing
import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

import pyarrow as pa
import pytest

import arterydb
from arterydb import migrate

lancedb = pytest.importorskip("lancedb")
boto3 = pytest.importorskip("boto3")

S0_BIN = Path.home() / ".local" / "bin" / "s0"
ACCESS = "artery"
SECRET = "artery-secret"
BUCKET = "artery-s3-tests"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class S0:
    def __init__(self, data: Path, port: int):
        self.data, self.port = data, port
        self.proc: subprocess.Popen | None = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["MINIO_ROOT_USER"] = ACCESS
        env["MINIO_ROOT_PASSWORD"] = SECRET
        self.proc = subprocess.Popen(
            [str(S0_BIN), "server", "--data", str(self.data), "--listen", f"127.0.0.1:{self.port}"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(200):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError("s0 exited before listening")
                time.sleep(0.05)
        else:
            raise RuntimeError("s0 did not listen")

    def stop(self, hard: bool = False) -> None:
        if self.proc is None:
            return
        if hard:
            self.proc.kill()
        else:
            self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.proc = None


@pytest.fixture
def s0(tmp_path):
    if not S0_BIN.exists():
        pytest.skip("s0 server not installed")
    server = S0(tmp_path / "s0data", free_port())
    server.start()
    s3 = boto3.client(
        "s3",
        endpoint_url=server.endpoint,
        aws_access_key_id=ACCESS,
        aws_secret_access_key=SECRET,
        region_name="us-east-1",
    )
    try:
        s3.create_bucket(Bucket=BUCKET)
    except Exception:
        pass
    yield server
    server.stop()


def options(server: S0, cache: Path) -> dict[str, str]:
    return {
        "aws_access_key_id": ACCESS,
        "aws_secret_access_key": SECRET,
        "aws_region": "us-east-1",
        "aws_endpoint": server.endpoint,
        "allow_http": "true",
        "virtual_hosted_style_request": "false",
        "cache_dir": str(cache),
    }


def rows(n: int = 120):
    return [
        {
            "id": i,
            "text": f"row {i} {'alpha' if i % 3 == 0 else 'beta'} shared",
            "category": "even" if i % 2 == 0 else "odd",
            "vector": [float(i), float(i % 17), 1.0],
        }
        for i in range(n)
    ]


def ids(table) -> list[int]:
    return sorted(row["id"] for row in table.search().select(["id"]).limit(100_000).to_list())


def test_s3_parity_with_lancedb(s0, tmp_path):
    uri = f"s3://{BUCKET}/parity-{time.time_ns()}"
    a_opts, l_opts = options(s0, tmp_path / "a-cache"), options(s0, tmp_path / "l-cache")
    data = rows()
    a_db = arterydb.connect(uri, storage_options=a_opts)
    l_db = lancedb.connect(uri, storage_options=l_opts)
    a = a_db.create_table("docs", data)
    l = l_db.create_table("docs", data)
    assert a_db.table_names() == ["docs"] == l_db.table_names()

    for tbl in (a, l):
        tbl.create_fts_index("text")

    a_vec = a.search([7.0, 7.0, 1.0]).where("category = 'odd'").limit(5).to_list()
    l_vec = l.search([7.0, 7.0, 1.0]).where("category = 'odd'").limit(5).to_list()
    assert [r["id"] for r in a_vec] == [r["id"] for r in l_vec]

    a_fts = a.search("alpha shared", query_type="fts").limit(8).to_list()
    l_fts = l.search("alpha shared", query_type="fts").limit(8).to_list()
    assert sorted(r["id"] for r in a_fts) == sorted(r["id"] for r in l_fts)
    a_scores = {r["id"]: r["_score"] for r in a_fts}
    l_scores = {r["id"]: r["_score"] for r in l_fts}
    for key, score in a_scores.items():
        assert score == pytest.approx(l_scores[key], abs=1e-5)

    a_hyb = a.search(query_type="hybrid").vector([6.0, 6.0, 1.0]).text("alpha").where("id % 3 = 0").limit(8).to_list()
    l_hyb = l.search(query_type="hybrid").vector([6.0, 6.0, 1.0]).text("alpha").where("id % 3 = 0").limit(8).to_list()
    assert sorted(r["id"] for r in a_hyb) == sorted(r["id"] for r in l_hyb)

    for tbl in (a, l):
        tbl.update(where="id = 2", values={"text": "changed beta"})
        tbl.delete("id = 4")
        tbl.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(
            [{"id": 2, "text": "merged beta", "category": "even", "vector": [2.0, 2.0, 1.0]},
             {"id": 500, "text": "new alpha", "category": "even", "vector": [500.0, 1.0, 1.0]}]
        )
        tbl.optimize()

    assert ids(a) == ids(l)
    assert a.count_rows() == len(ids(a)) == l.count_rows()

    # Versions, tags and a fresh connection.
    a.tags.create("kept", 1)
    assert a.tags.list().get("kept")
    assert a.list_versions()[0]["version"] == 1
    reopened = arterydb.connect(uri, storage_options=a_opts).open_table("docs")
    assert ids(reopened) == ids(l)

    # Branches are copy-on-write and isolated from main.
    dev = reopened.branches.create("dev")
    dev.add([{"id": 900, "text": "branch only", "category": "even", "vector": [900.0, 1.0, 1.0]}])
    assert 900 in ids(dev) and 900 not in ids(reopened)
    reopened.branches.cherry_pick("dev")
    assert 900 in ids(reopened)
    reopened.branches.delete("dev")


def _add_worker(uri: str, opts: dict[str, str], worker: int, batches: int, batch: int) -> None:
    db = arterydb.connect(uri, storage_options=opts)
    table = db.open_table("conc")
    for b in range(batches):
        table.add([
            {
                "id": worker * 100_000 + b * batch + i,
                "text": f"writer {worker} batch {b}",
                "vector": [float(worker), float(b), float(i), 1.0],
            }
            for i in range(batch)
        ])


def test_s3_multiprocess_writers_lose_no_rows(s0, tmp_path):
    uri = f"s3://{BUCKET}/conc-{time.time_ns()}"
    opts = options(s0, tmp_path / "cache")
    arterydb.connect(uri, storage_options=opts).create_table(
        "conc", [{"id": -1, "text": "seed", "vector": [0.0, 0.0, 0.0, 1.0]}]
    )
    workers, batches, batch = 4, 4, 8
    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(target=_add_worker, args=(uri, opts, w, batches, batch))
        for w in range(1, workers + 1)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(90)
    assert [p.exitcode for p in procs] == [0] * workers, [p.exitcode for p in procs]
    table = arterydb.connect(uri, storage_options=opts).open_table("conc")
    found = set(ids(table))
    expected = {-1} | {
        w * 100_000 + b * batch + i
        for w in range(1, workers + 1)
        for b in range(batches)
        for i in range(batch)
    }
    assert found == expected
    assert table.count_rows() == len(expected)


def test_s3_kill_and_restart_recovery(s0, tmp_path):
    uri = f"s3://{BUCKET}/restart-{time.time_ns()}"
    opts = options(s0, tmp_path / "cache")
    db = arterydb.connect(uri, storage_options=opts)
    table = db.create_table("t", rows(40))
    table.optimize()
    table.add([{"id": 1000, "text": "before kill", "category": "even", "vector": [1000.0, 1.0, 1.0]}])
    before = ids(table)
    table.close()

    s0.stop(hard=True)
    s0.start()

    again = arterydb.connect(uri, storage_options=opts).open_table("t")
    assert ids(again) == before
    assert again.search([1000.0, 1.0, 1.0]).limit(1).to_list()[0]["id"] == 1000
    again.add([{"id": 1001, "text": "after restart", "category": "even", "vector": [1001.0, 1.0, 1.0]}])
    again.optimize()
    assert 1001 in ids(again)


def test_s3_warm_cache_search_is_faster_and_equal(s0, tmp_path):
    uri = f"s3://{BUCKET}/cache-{time.time_ns()}"
    setup = options(s0, tmp_path / "setup-cache")
    big = [
        {"id": i, "text": "lorem ipsum dolor sit amet " * 12, "vector": [float(i % 31), 1.0, 2.0]}
        for i in range(3000)
    ]
    table = arterydb.connect(uri, storage_options=setup).create_table("t", big)
    table.optimize()
    expected = [r["id"] for r in table.search().where("id >= 10").limit(5).to_list()]
    table.close()

    cache = tmp_path / "cold-cache"
    t0 = time.perf_counter()
    cold_db = arterydb.connect(uri, storage_options=options(s0, cache))
    cold_tbl = cold_db.open_table("t")
    cold_res = [r["id"] for r in cold_tbl.search().where("id >= 10").limit(5).to_list()]
    cold_time = time.perf_counter() - t0
    cold_tbl.close()

    # Warm connection: same cache directory; head refresh is a 304 and segments are mmap'd.
    warm_db = arterydb.connect(uri, storage_options=options(s0, cache))
    warm_tbl = warm_db.open_table("t")
    assert [r["id"] for r in warm_tbl.search().where("id >= 10").limit(5).to_list()] == cold_res == expected
    times = []
    for _ in range(3):
        t0 = time.perf_counter()
        res = [r["id"] for r in warm_tbl.search().where("id >= 10").limit(5).to_list()]
        times.append(time.perf_counter() - t0)
        assert res == cold_res
    warm_time = min(times)
    warm_tbl.close()
    assert any(p.name.startswith("seg-") for p in cache.rglob("seg-*.art"))
    assert warm_time < cold_time, f"warm {warm_time:.4f}s not faster than cold {cold_time:.4f}s"


def test_file_uri_round_trip(tmp_path):
    path = tmp_path / "with space"
    path.mkdir()
    uri = "file://" + quote(str(path))
    db = arterydb.connect(uri)
    table = db.create_table("t", [{"id": 1, "text": "hello", "vector": [1.0, 2.0]}])
    table.add([{"id": 2, "text": "world", "vector": [3.0, 4.0]}])
    assert table.count_rows() == 2
    table.close()
    again = arterydb.connect(path).open_table("t")
    assert sorted(r["id"] for r in again.to_arrow().to_pylist()) == [1, 2]


def test_migrate_to_s3(s0, tmp_path):
    src = tmp_path / "lance-db"
    data = rows(120)
    lancedb.connect(src).create_table("docs", data)
    cache = tmp_path / "migrate-cache"
    dest = f"s3://{BUCKET}/migrated-{time.time_ns()}"
    args = [str(src / "docs.lance"), "--to", dest]
    for key, value in options(s0, cache).items():
        args += ["--storage-option", f"{key}={value}"]
    assert migrate.main(args) == 0
    table = arterydb.connect(dest, storage_options=options(s0, cache)).open_table("docs")
    assert table.count_rows() == len(data)
    assert sorted(r["id"] for r in table.to_arrow().to_pylist()) == sorted(r["id"] for r in data)
    nearest = table.search([7.0, 7.0, 1.0]).limit(1).to_list()[0]
    assert nearest["id"] == 7
