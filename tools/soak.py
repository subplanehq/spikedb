#!/usr/bin/env python3
"""Runs mixed work on ArteryDB for hours, looking for leaks, wrong answers and slow decay.

    tools/build.sh
    python3 tools/soak.py --dir /tmp/soak --minutes 240      # every workload, side by side
    python3 tools/soak.py --dir /tmp/soak --report           # what it has found so far

Not part of tools/check.sh. Each workload is a process of its own that goes through the Python
package, keeps a model of what the table must hold, and compares the two all the time: contents, row
counts, filters, text matches, and nearest neighbors against exact search. About every ten seconds it
appends a sample of its memory, open files, disk use, latency and recall to `<dir>/<workload>.jsonl`.

Kill it whenever you like. The same command goes on where it stopped, after checking that the table
holds everything that was done, with the step that was cut short either whole or absent. A wrong
answer stops the workload and ends its file with a `failed` line.

`ARTERYDB_LIBRARY` picks another build of the library.
"""

import argparse
import collections
import dataclasses
import datetime
import gc
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

# Before pyarrow is imported: its default pool keeps freed memory, which would hide or fake a leak.
os.environ.setdefault("ARROW_DEFAULT_MEMORY_POOL", "system")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bindings" / "python"))

SAMPLE_SECONDS = 10
WORDS = 3000
TAGS = 20
RECALL_QUERIES = 40
# How long old versions stay. By default it is 7 days, and disk use would grow until then.
KEEP = datetime.timedelta(seconds=30)
VERSIONS_EVERY = 20  # steps


@dataclasses.dataclass(frozen=True)
class Workload:
    about: str
    rows: int  # live rows to hold steady at, or to grow to before starting over
    batch: int = 100
    dim: int = 64
    encoding: str = "f32"
    metric: str = "l2"
    optimize_every: int | None = 100  # steps
    reopen_every: int | None = 500
    index_every: int | None = None  # rebuild the index, linked by tag
    searches: int = 4  # per step
    grow: bool = False  # only add, then drop the table and start over
    threads: bool = False  # every call from a new thread, searches beside writes
    processes: int = 0  # others that write, optimize and search the same table
    mistakes: bool = False  # calls that must fail, all the time
    side_tables: bool = False  # create, abandon and drop small tables
    pool: int = 1  # threads the library may use; more, and the workloads mostly slow each other


WORKLOADS = {
    "steady": Workload("adds and deletes at a constant size, optimized now and then", 20_000),
    "codes": Workload("the same with int8 cosine vectors, and the index rebuilt now and then", 10_000, dim=256, encoding="i8", metric="cosine", index_every=700),
    "never": Workload("the same without ever calling optimize", 2_000, batch=20, optimize_every=None, reopen_every=5_000),
    "alone": Workload("large enough to optimize itself, searched meanwhile", 25_000, batch=200, optimize_every=None, reopen_every=700, threads=True, pool=2),
    "small": Workload("one row at a time, optimized often", 3_000, batch=1, dim=32, optimize_every=50, searches=1),
    "grow": Workload("adds only, up to a size, then the table is dropped", 60_000, batch=500, dim=32, grow=True),
    "reopen": Workload("opened anew at every step, beside short-lived tables", 2_000, optimize_every=7, reopen_every=1, side_tables=True),
    "threads": Workload("each call from its own thread", 10_000, dim=32, threads=True, pool=3),
    "processes": Workload("one table written, optimized and searched by four processes", 10_000, dim=32, optimize_every=25, processes=3),
    "mistakes": Workload("calls that fail between those that work", 5_000, dim=32, mistakes=True),
}


class Wrong(Exception):
    """The table's answer is not the model's."""


class Model:
    """What the table must hold. Rows are made from a pool that ids run through again and again, so
    the model itself never grows."""

    def __init__(self, w: Workload):
        import numpy as np

        self.w, self.pool = w, w.rows * 2 + w.batch * 2
        rng = np.random.default_rng(7)
        # Clusters that follow each other, so new rows are not like old ones.
        centers = rng.normal(size=(self.pool // 200 + 1, w.dim))
        noise = rng.normal(size=(self.pool, w.dim))
        self.vectors = (centers[np.arange(self.pool) // 200] + 0.7 * noise).astype("float32")
        self.words = np.minimum(rng.zipf(1.3, size=(self.pool, 8)), WORDS)
        self.texts = [" ".join(f"w{x}" for x in row) for row in self.words]
        self.tags = rng.integers(0, TAGS, self.pool)
        self.scores = rng.integers(0, 1000, self.pool) / 8
        self.clear()

    def clear(self) -> None:
        import numpy as np

        self.live = np.zeros(self.pool, bool)
        self.next = 0

    def apply(self, op: list) -> None:
        kind, value = op
        if kind == "add":
            self.live[self.slots(self.next, value)] = True
            self.next += value
        elif kind == "below":
            slots = self.live.nonzero()[0]
            self.live[slots[self.ids_of(slots) < value]] = False
        elif kind == "ids":
            self.live[[i % self.pool for i in value]] = False
        elif kind == "set":
            self.live[:] = False
            self.live[[i % self.pool for i in value]] = True
        elif kind == "drop":
            self.clear()

    def slots(self, first: int, n: int):
        import numpy as np

        return np.arange(first, first + n) % self.pool

    def ids_of(self, slots):
        """A live slot holds the newest id that maps to it."""
        last = self.next - 1
        return last - (last - slots) % self.pool

    def ids(self):
        import numpy as np

        return np.sort(self.ids_of(self.live.nonzero()[0]))

    def batch(self, first: int, n: int):
        import numpy as np

        return self.rows(np.arange(first, first + n))

    def rows(self, ids):
        import pyarrow as pa

        at = ids % self.pool
        tags = [f"t{x}" for x in self.tags[at]]
        return pa.table(
            {
                "id": ids,
                "vector": pa.FixedSizeListArray.from_arrays(self.vectors[at].ravel(), self.w.dim),
                "tag": tags,
                "text": [self.texts[i] for i in at],
                # Some are missing.
                "score": pa.array(self.scores[at], mask=self.tags[at] == 0),
            },
            schema=self.schema(),
        )

    def schema(self):
        import pyarrow as pa

        how = {"artery.encoding": self.w.encoding, "artery.metric": self.w.metric}
        return pa.schema(
            [
                pa.field("id", pa.int64()),
                pa.field("vector", pa.list_(pa.float32(), self.w.dim), metadata=how),
                pa.field("tag", pa.string()),
                pa.field("text", pa.string()),
                pa.field("score", pa.float64()),
            ]
        )

    def nearest(self, query, k: int, mask):
        import numpy as np

        at = (self.live & mask).nonzero()[0]
        rows = self.vectors[at]
        if self.w.metric == "cosine":
            dist = -(rows @ query) / np.linalg.norm(rows, axis=1)
        else:
            dist = ((rows - query) ** 2).sum(axis=1)
        return set(self.ids_of(at[np.argsort(dist)[:k]]).tolist())


def help_out(root: str, inbox) -> None:
    """Another process with the table open. Does what it is told, and searches in between."""
    import ctypes

    import arterydb
    import pyarrow as pa

    ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # die with the parent, whatever happens to it
    table = arterydb.connect(root).open_table("t")
    vector = table.schema.field("vector").type
    query = [0.1] * vector.list_size
    while True:
        try:
            if not inbox.poll():
                for row in table.search(query).where("score > 3").limit(20).to_list():
                    if row["tag"] == "t0" or not row["text"].startswith("w"):
                        raise Wrong(f"a search from another process found {row}")
                time.sleep(0.02)
                continue
            kind, value = inbox.recv()
            if kind == "add":
                table.add(pa.ipc.open_stream(value).read_all())
            elif kind == "delete":
                inbox.send(table.delete(value))
                continue
            elif kind == "optimize":
                table.optimize(cleanup_older_than=KEEP)
            elif kind == "reopen":
                table.close()
                table = arterydb.connect(root).open_table("t")
            inbox.send(None)
        except (EOFError, BrokenPipeError):
            return
        except Exception as error:
            inbox.send(error)


class Helpers:
    def __init__(self, count: int, root: Path):
        import multiprocessing

        spawn = multiprocessing.get_context("spawn")
        self.processes, self.pipes = [], []
        for _ in range(count):
            ours, theirs = spawn.Pipe()
            process = spawn.Process(target=help_out, args=(str(root), theirs), daemon=True)
            process.start()
            theirs.close()
            self.processes.append(process)
            self.pipes.append(ours)
        self.optimizing: float | None = None  # since when the first one has been

    def ask(self, which: int, kind: str, value=None):
        self.pipes[which].send((kind, value))
        return self.answer(which)

    def answer(self, which: int):
        got = self.pipes[which].recv()
        if isinstance(got, Exception):
            raise got
        return got

    def optimize(self) -> None:
        """Starts it, beside whatever else is going on."""
        if self.optimizing is None:
            self.pipes[0].send(("optimize", None))
            self.optimizing = time.perf_counter()

    def optimized(self) -> float | None:
        """How long the last one took, once it is over."""
        if self.optimizing is None or not self.pipes[0].poll():
            return None
        self.answer(0)
        took, self.optimizing = time.perf_counter() - self.optimizing, None
        return took


class Soak:
    def __init__(self, name: str, root: Path):
        self.name, self.w = name, WORKLOADS[name]
        self.root, self.data = root, root / name
        self.log = root / f"{name}.jsonl"
        self.state, self.journal_path = root / f"{name}.state", root / f"{name}.journal"
        self.model = Model(self.w)
        self.random = random.Random()
        self.times: dict[str, list[float]] = {}
        self.steps = 0
        self.seconds = 0.0  # over all runs
        self.lock = threading.Lock()
        # Versions of the table with the ids they hold and when that was, newest last.
        self.versions = collections.deque(maxlen=4)
        self.tagged: list[int] | None = None  # what the version named "kept" holds
        self.held = None  # a table that shows an old version for long, and what it holds

    # Starting, stopping and starting again

    def start(self) -> None:
        import arterydb

        if self.state.exists():
            saved = json.loads(self.state.read_text())
            self.steps, self.seconds = saved["steps"], saved["seconds"]
            self.model.next = saved["next"]
            if saved["ids"]:
                self.model.live[[i % self.model.pool for i in saved["ids"]]] = True
        ops = []
        for line in self.journal_path.read_text().splitlines() if self.journal_path.exists() else []:
            ops.append(json.loads(line))
        self.db = arterydb.connect(self.data)
        for op in ops[:-1]:
            self.model.apply(op)
        exists = "t" in self.db.table_names()
        if not exists:
            if ops and ops[-1][0] == "drop":
                self.model.apply(ops.pop())
            if len(self.model.ids()):
                raise Wrong("the table is gone")
            self.model.clear()
            ops = []
        self.table = self.db.open_table("t") if exists else self.db.create_table("t", schema=self.model.schema())
        if ops and self.table_ids() != self.model.ids().tolist():
            self.model.apply(ops[-1])
        self.audit()
        if "kept" in self.table.tags.list():
            self.table.tags.delete("kept")
        self.helpers = Helpers(self.w.processes, self.data) if self.w.processes else None
        self.journal = open(self.journal_path, "a")
        self.save()

    def save(self) -> None:
        state = {"steps": self.steps, "seconds": self.seconds, "next": self.model.next, "ids": self.model.ids().tolist()}
        new = self.state.with_suffix(".new")
        new.write_text(json.dumps(state))
        os.replace(new, self.state)
        self.journal.truncate(0)

    def write(self, op: list, act) -> None:
        """Notes what is about to happen, does it, and follows in the model."""
        self.journal.write(json.dumps(op) + "\n")
        self.journal.flush()
        act()
        self.model.apply(op)

    def timed(self, kind: str, call):
        """Runs `call`, from a thread of its own if the workload says so."""

        def run():
            start = time.perf_counter()
            try:
                out.append(call())
            except BaseException as error:
                failed.append(error)
            took = time.perf_counter() - start
            with self.lock:
                self.times.setdefault(kind, []).append(took)

        out, failed = [], []
        if self.w.threads:
            t = threading.Thread(target=run)
            t.start()
            t.join()
        else:
            run()
        if failed:
            raise failed[0]
        return out[0]

    # Work

    def step(self) -> None:
        w, m = self.w, self.model
        self.steps += 1
        beside = None
        if w.threads:
            # Searches that overlap the writes. What they find changes under them, so only ask
            # that they work.
            stop, trouble = threading.Event(), []
            beside = threading.Thread(target=self.search_until, args=(stop, trouble))
            beside.start()
        try:
            n = self.random.randint(1, 2 * w.batch - 1) if w.batch > 1 else 1
            rows = m.batch(m.next, n)
            if not w.grow and m.live.any() and self.random.random() < 0.3:
                self.merge(n)
            else:
                self.write(["add", n], lambda: self.timed("add", lambda: self.add(rows)))
            if not w.grow:
                self.delete()
            if w.optimize_every and self.steps % w.optimize_every == 0:
                if self.helpers:
                    self.helpers.optimize()
                else:
                    self.timed("optimize", lambda: self.table.optimize(cleanup_older_than=KEEP))
            elif not w.optimize_every and self.steps % 500 == 0:
                self.timed("clean", lambda: self.table.cleanup_old_versions(KEEP))
            if self.helpers and (took := self.helpers.optimized()):
                self.times.setdefault("optimize", []).append(took)
            if w.index_every and self.steps % w.index_every == 0:
                self.timed("create_index", lambda: self.table.create_index(filter_column="tag"))
        finally:
            if beside:
                stop.set()
                beside.join()
        if beside and trouble:
            raise trouble[0]
        for _ in range(w.searches):
            self.search()
        if w.mistakes:
            self.mistakes()
        if w.side_tables:
            self.side_table()
        if self.steps % VERSIONS_EVERY == 0:
            self.old_versions()
        if w.reopen_every and self.steps % w.reopen_every == 0:
            self.reopen()
        if w.grow and m.live.sum() + 2 * w.batch > w.rows:
            self.audit()
            self.write(["drop", 0], lambda: self.db.drop_table("t"))
            self.table = self.db.create_table("t", schema=m.schema())
            self.versions.clear()
            self.tagged = self.held = None

    def old_versions(self) -> None:
        """Looks at the table as it was, and sometimes makes it that again."""
        import arterydb

        m, turn = self.model, self.steps // VERSIONS_EVERY
        recent = [v for v in self.versions if time.time() - v[2] < KEEP.total_seconds() / 2]
        if recent:
            version, ids, _ = self.random.choice(recent)
            self.timed("checkout", lambda: self.table.checkout(version))
            self.check_version(self.table, version, ids)
            # The model has no place for rows older than its pool goes back.
            fits = not ids or ids[0] >= m.next - m.pool + 2 * self.w.batch
            if turn % 10 == 0 and fits and not self.w.grow:
                self.write(["set", ids], lambda: self.timed("restore", self.table.restore))
            else:
                self.table.checkout_latest()
        if self.tagged is not None:
            self.table.checkout("kept")
            self.check_version(self.table, "kept", self.tagged)
            self.table.checkout_latest()
        if self.held:
            self.check_version(*self.held)
        now = (self.table.version, m.ids().tolist(), time.time())
        self.versions.append(now)
        if turn % 15 == 0:
            tags = self.table.tags
            self.timed("tag", lambda: (tags.create if self.tagged is None else tags.update)("kept", now[0]))
            self.tagged = now[1]
        if turn % 25 == 0:
            old = arterydb.connect(self.data).open_table("t")
            old.checkout(now[0])
            self.held = (old, *now[:2])

    def check_version(self, table, version, ids: list[int]) -> None:
        found = sorted(table.search().select(["id"]).to_arrow()["id"].to_pylist())
        if found != ids or table.count_rows() != len(ids):
            raise Wrong(f"version {version} holds {len(found)} rows, not {len(ids)}")
        near = table.search(self.query()).limit(10).to_arrow()["id"].to_pylist()
        if len(near) != min(10, len(ids)) or not set(near) <= set(ids):
            raise Wrong(f"version {version} found {near}")

    def merge(self, n: int) -> None:
        """Adds `n` rows in one step with writing some others again, by a merge and then by an update.
        Those stay as they were, so the model need not know."""
        import numpy as np

        m = self.model
        ids = m.ids()
        old = np.array(sorted(self.random.sample(ids.tolist(), min(n, len(ids)))))
        rows = m.rows(np.concatenate([old, np.arange(m.next, m.next + n)]))

        def act():
            merge = self.table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all()
            done = self.timed("merge", lambda: merge.execute(rows))
            if (done.num_updated_rows, done.num_inserted_rows) != (len(old), n):
                raise Wrong(f"{done}, not {len(old)} updated and {n} inserted")

        self.write(["add", n], act)
        low, high = int(old[0]), int(old[0]) + 2 * n
        want = int(((ids >= low) & (ids < high)).sum()) + max(0, min(high, m.next) - max(low, m.next - n))
        done = self.timed("update", lambda: self.table.update(f"id >= {low} AND id < {high}", values_sql={"score": "score + 1 - 1"}))
        if done.rows_updated != want:
            raise Wrong(f"updated {done.rows_updated} rows, not {want}")

    def writer(self) -> int | None:
        """Which helper writes now. `None` for this process."""
        busy = self.helpers and self.helpers.optimizing is not None
        return self.random.choice([None, *range(1 if busy else 0, self.w.processes)])

    def add(self, rows) -> None:
        import pyarrow as pa

        if (which := self.writer()) is None:
            return self.table.add(rows)
        out = pa.BufferOutputStream()
        with pa.ipc.new_stream(out, rows.schema) as stream:
            stream.write_table(rows)
        self.helpers.ask(which, "add", out.getvalue().to_pybytes())

    def delete_where(self, where: str) -> int:
        which = self.writer()
        done = self.table.delete(where) if which is None else self.helpers.ask(which, "delete", where)
        return done.num_deleted_rows

    def delete(self) -> None:
        m = self.model
        ids = m.ids()
        extra = len(ids) - self.w.rows
        if extra > 0:
            # Half of what is too much goes from anywhere, the rest from the old end.
            some = sorted(self.random.sample(ids.tolist(), extra // 2 + 1)[:200])
            self.delete_rows(["ids", some], len(some), f"id IN ({', '.join(map(str, some))})")
            ids = m.ids()
        # Whatever its number, a row has to go before the model's pool comes round to its place.
        cut = int(max(ids[max(len(ids) - self.w.rows, 0)], m.next - m.pool + 2 * self.w.batch))
        if n := int((ids < cut).sum()):
            self.delete_rows(["below", cut], n, f"id < {cut}")

    def delete_rows(self, op: list, want: int, where: str) -> None:
        def act():
            got = self.timed("delete", lambda: self.delete_where(where))
            if got != want:
                raise Wrong(f"deleted {got} rows, not {want}")

        self.write(op, act)

    def query(self, stored: bool = False):
        """A vector near some row that was in the table lately, or with `stored` near one that is."""
        import numpy as np

        if stored:
            slot = np.random.choice(self.model.live.nonzero()[0])
        else:
            slot = self.random.randrange(max(self.model.next - self.w.rows, 0), self.model.next) % self.model.pool
        return self.model.vectors[slot] + np.random.normal(size=self.w.dim).astype("float32") * 0.3

    def search(self) -> None:
        m, kind = self.model, self.random.choice(("vector", "filtered", "text", "hybrid", "count"))
        tag = self.random.randrange(TAGS)
        where, tagged = f"tag = 't{tag}'", m.tags == tag
        if kind == "count":
            got = self.timed(kind, lambda: self.table.count_rows(where))
            want = int((m.live & tagged).sum())
            if got != want or self.table.count_rows() != int(m.live.sum()):
                raise Wrong(f"counted {got} rows where {where}, not {want}")
            return
        if kind == "text":
            word = self.random.randint(20, WORDS - 1)
            found = self.timed(kind, lambda: self.table.search(f"w{word}", query_type="fts", fts_columns="text").limit(self.w.rows * 2).to_arrow())
            want = m.ids_of((m.live & (m.words == word).any(axis=1)).nonzero()[0])
            if sorted(found["id"].to_pylist()) != sorted(want.tolist()):
                raise Wrong(f"text search for w{word} found {len(found)} rows, not {len(want)}")
            self.check_rows(found)
            return
        q = self.query()
        if kind == "hybrid":
            word = self.random.randint(1, 50)
            found = self.timed(kind, lambda: self.table.search(query_type="hybrid", fts_columns="text").vector(q).text(f"w{word}").limit(10).to_arrow())
            want = min(10, int(m.live.sum()))
        elif kind == "filtered":
            found = self.timed(kind, lambda: self.table.search(q).where(where).limit(10).to_arrow())
            want = min(10, int((m.live & tagged).sum()))
            if set(found["tag"].to_pylist()) - {f"t{tag}"}:
                raise Wrong(f"rows that are not {where}")
        else:
            found = self.timed(kind, lambda: self.table.search(q).limit(10).to_arrow())
            want = min(10, int(m.live.sum()))
        if len(found) != want:
            raise Wrong(f"{kind} search found {len(found)} rows, not {want}")
        self.check_rows(found)

    def search_until(self, stop: threading.Event, trouble: list) -> None:
        import arterydb

        while not stop.is_set():
            try:
                threads = [threading.Thread(target=lambda: arterydb.connect(self.data).open_table("t").search(self.model.vectors[0]).limit(5).to_arrow()) for _ in range(2)]
                for t in threads:
                    t.start()
                self.table.search("w5", query_type="fts").where("score > 3").to_arrow()
                for t in threads:
                    t.join()
            except Exception as error:
                trouble.append(error)
                return

    def mistakes(self) -> None:
        q = self.query()
        bad = (
            lambda: self.table.search(q[:-1]).to_arrow(),
            lambda: self.table.search(q * float("nan")).to_arrow(),
            lambda: self.table.search(q).where("tag = ").to_arrow(),
            lambda: self.table.search(q).where("nothing = 3").to_arrow(),
            lambda: self.table.search(q).select(["nothing"]).to_arrow(),
            lambda: self.table.delete("id = 'x'"),
            lambda: self.table.add([{"id": 1, "vector": [float("nan")] * self.w.dim, "tag": "a", "text": "b", "score": 1.0}]),
            lambda: self.table.create_index(vector_column_name="tag"),
            lambda: self.db.open_table("missing"),
            lambda: self.db.create_table("t", schema=self.model.schema()),
            lambda: self.db.create_table("a/b", schema=self.model.schema()),
        )
        for call in bad:
            try:
                call()
            except Exception:
                continue
            raise Wrong(f"mistake {bad.index(call)} was accepted")

    def side_table(self) -> None:
        name = f"side{self.random.randrange(5)}"
        t = self.db.create_table(name, self.model.batch(0, 1100), mode="overwrite")
        t.create_index(metric="dot", encoding="f16")
        t.search(self.model.vectors[0]).limit(3).to_arrow()
        if self.random.random() < 0.5:
            self.db.drop_table(name)
        # Otherwise it is left open, for the garbage collector to close.

    def reopen(self) -> None:
        import arterydb

        self.table.close()
        self.db = arterydb.connect(self.data)
        self.table = self.timed("open", lambda: self.db.open_table("t"))
        if self.helpers:
            self.helpers.ask(self.random.randrange(1, self.w.processes), "reopen")

    # Checks and measurements

    def check_rows(self, found) -> None:
        import numpy as np

        m = self.model
        ids = found["id"].to_numpy()
        at = ids % m.pool
        if len(set(ids.tolist())) != len(ids):
            raise Wrong("the same row twice")
        if len(ids) and (not m.live[at].all() or (m.ids_of(at) != ids).any()):
            raise Wrong("a deleted row came back")
        if found["text"].to_pylist() != [m.texts[i] for i in at]:
            raise Wrong("text of another row")
        want = [None if m.tags[i] == 0 else m.scores[i] for i in at]
        if found["score"].to_pylist() != want:
            raise Wrong("score of another row")
        if len(ids) and self.w.encoding == "f32":
            got = found["vector"].combine_chunks().flatten().to_numpy().reshape(-1, self.w.dim)
            if not np.array_equal(got, m.vectors[at]):
                raise Wrong("vector of another row")

    def table_ids(self) -> list[int]:
        return sorted(self.table.search().select(["id"]).to_arrow()["id"].to_pylist())

    def audit(self) -> None:
        """Compares every row."""
        found = self.table.to_arrow()
        if sorted(found["id"].to_pylist()) != self.model.ids().tolist():
            raise Wrong(f"the table holds {len(found)} rows, the model {int(self.model.live.sum())}")
        self.check_rows(found)

    def recall(self) -> dict:
        import numpy as np

        m = self.model
        if m.live.sum() < 10:
            return {}
        out = {}
        for kind in ("vector", "filtered"):
            hits = wanted = 0
            for _ in range(RECALL_QUERIES):
                # Restoring an old version takes away the newest rows, and graphs find less of what is
                # far from every row: that would pass for decay.
                q, tag = self.query(stored=True), self.random.randrange(TAGS)
                mask = m.tags == tag if kind == "filtered" else np.ones(m.pool, bool)
                search = self.table.search(q).limit(10).select(["id"])
                if kind == "filtered":
                    search = search.where(f"tag = 't{tag}'")
                want = m.nearest(q, 10, mask)
                hits += len(want & set(search.to_arrow()["id"].to_pylist()))
                wanted += len(want)
            out[kind] = round(hits / max(wanted, 1), 4)
        return out

    def sample(self) -> None:
        import pyarrow as pa

        self.audit()
        self.table.verify()
        recall = self.recall()
        gc.collect()
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
        maps = Path("/proc/self/maps").read_text().splitlines()
        files = [f.stat() for f in self.data.rglob("*") if f.is_file()]
        ours = self.data / "t.artery"
        line = {
            "minutes": round(self.seconds / 60, 2),
            "pid": os.getpid(),
            "steps": self.steps,
            "rows": int(self.model.live.sum()),
            "added": self.model.next,
            "anon_mb": anon_mb(os.getpid()),
            "file_mb": round(int(status["RssFile"].split()[0]) / 1024, 2),
            "helpers_mb": round(sum(anon_mb(p.pid) for p in self.helpers.processes), 2) if self.helpers else 0,
            "helpers_fds": sum(len(os.listdir(f"/proc/{p.pid}/fd")) for p in self.helpers.processes) if self.helpers else 0,
            "arrow_mb": round(pa.total_allocated_bytes() / 2**20, 2),
            "threads": int(status["Threads"]),
            "fds": len(os.listdir("/proc/self/fd")),
            "maps": len(maps),
            "deleted_maps": sum("(deleted)" in x and str(self.data) in x for x in maps),
            "files": len(files),
            "disk_mb": round(sum(f.st_blocks for f in files) * 512 / 2**20, 2),
            "versions": len(self.table.list_versions()),
            "segments": len(list(ours.glob("seg-*"))),
            "log_mb": round(sum(f.stat().st_size for f in ours.glob("wal-*")) / 2**20, 2),
            "recall": recall,
            "ms": {},
        }
        for kind, times in sorted(self.times.items()):
            times.sort()
            line["ms"][kind] = [round(times[len(times) // 2] * 1000, 3), round(times[len(times) * 99 // 100] * 1000, 3)]
        self.times = {}
        with open(self.log, "a") as log:
            log.write(json.dumps(line) + "\n")
        self.save()

    def run(self, minutes: float) -> None:
        self.start()
        last = time.monotonic()
        while self.seconds < minutes * 60:
            due = last + SAMPLE_SECONDS
            while time.monotonic() < due:
                self.step()
            now = time.monotonic()
            self.seconds += now - last
            last = now
            self.sample()


def anon_mb(pid: int) -> float:
    """Memory that is the process's own, not of files."""
    lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    return round(next(int(x.split()[1]) for x in lines if x.startswith("RssAnon")) / 1024, 2)


def child(name: str, root: Path, minutes: float) -> int:
    soak = Soak(name, root)
    try:
        soak.run(minutes)
        return 0
    except Exception as error:
        with open(soak.log, "a") as log:
            log.write(json.dumps({"failed": repr(error), "steps": soak.steps, "trace": traceback.format_exc()}) + "\n")
        traceback.print_exc()
        return 1


def keep_running(command: list[str], pool: int, kill_minutes: float | None) -> None:
    env = {"BLOOD_THREADS": str(pool), "OPENBLAS_NUM_THREADS": "1", **os.environ}
    while True:
        process = subprocess.Popen(command, env=env)
        try:
            process.wait(kill_minutes and kill_minutes * 60 * random.uniform(0.5, 1.5))
            return
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def report(root: Path) -> int:
    """Compares the middle of each run to its end: the start is still warming up."""
    bad = 0
    for path in sorted(root.glob("*.jsonl")):
        lines = [json.loads(line) for line in path.read_text().splitlines()]
        failures = [x for x in lines if "failed" in x]
        samples = [x for x in lines if "failed" not in x]
        bad += len(failures)
        print(f"\n{path.stem}: {WORKLOADS[path.stem].about}")
        for f in failures:
            print(f"  FAILED at step {f['steps']}: {f['failed']}")
        if len(samples) < 4:
            continue
        size = max(len(samples) // 4, 1)
        parts = [samples[i * size : (i + 1) * size] for i in range(4)]
        end = samples[-1]
        print(f"  {end['minutes']:.0f} minutes, {end['steps']:,} steps, {end['added']:,} rows added since the table was made")
        print(f"  {'mean of each quarter':<22}" + "".join(f"{f'{i + 1}':>10}" for i in range(4)))

        def show(label, pick):
            means = []
            for part in parts:
                values = [v for x in part if (v := pick(x)) is not None]
                means.append(sum(values) / len(values) if values else None)
            if any(means):
                print(f"  {label:<22}" + "".join(f"{'-' if v is None else f'{v:.3f}':>10}" for v in means))

        for key in ("rows", "anon_mb", "file_mb", "helpers_mb", "helpers_fds", "arrow_mb", "threads", "fds", "maps", "deleted_maps", "files", "versions", "segments", "disk_mb", "log_mb"):
            show(key, lambda x: x.get(key))
        for kind in ("vector", "filtered"):
            show(f"recall {kind}", lambda x: x["recall"].get(kind))
        for kind in sorted({k for x in samples for k in x["ms"]}):
            show(f"{kind} p50 ms", lambda x: x["ms"].get(kind, [None])[0])
            show(f"{kind} p99 ms", lambda x: x["ms"].get(kind, [None, None])[1])
    return 1 if bad else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, required=True, help="where the tables and samples go")
    parser.add_argument("--minutes", type=float, default=60, help="how long each workload runs, over all runs")
    parser.add_argument("--workloads", default=",".join(WORKLOADS), help="some of: %(default)s")
    parser.add_argument("--kill-minutes", type=float, help="kill each workload about this often, and start it again")
    parser.add_argument("--fresh", action="store_true", help="forget earlier runs of these workloads")
    parser.add_argument("--report", action="store_true", help="only print what was found so far")
    parser.add_argument("--alone", action="store_true", help="never call optimize, with tables large enough to do it by themselves")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.dir.mkdir(parents=True, exist_ok=True)
    if args.alone:
        for name, w in WORKLOADS.items():
            WORKLOADS[name] = dataclasses.replace(w, optimize_every=None, rows=max(w.rows, 25_000))
    if args.child:
        return child(args.child, args.dir, args.minutes)
    if not args.report:
        names = args.workloads.split(",")
        if unknown := set(names) - set(WORKLOADS):
            parser.error(f"no such workload: {', '.join(sorted(unknown))}")
        for name in names if args.fresh else []:
            shutil.rmtree(args.dir / name, ignore_errors=True)
            for end in ("jsonl", "state", "journal"):
                (args.dir / f"{name}.{end}").unlink(missing_ok=True)
        command = [sys.executable, __file__, "--dir", str(args.dir), "--minutes", str(args.minutes), *(["--alone"] if args.alone else []), "--child"]
        keepers = [threading.Thread(target=keep_running, args=([*command, n], WORKLOADS[n].pool, args.kill_minutes)) for n in names]
        for k in keepers:
            k.start()
        for k in keepers:
            k.join()
    return report(args.dir)


if __name__ == "__main__":
    sys.exit(main())
