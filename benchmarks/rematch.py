#!/usr/bin/env python3
"""ArteryDB against Qdrant Edge at equal recall, taking turns. See "The rematch" in README.md.

    python benchmarks/rematch.py labels --data DIR              # once per data set: labels and exact answers
    python benchmarks/rematch.py build --data DIR --tables T    # every table, one after another
    python benchmarks/rematch.py turns --data DIR --tables T    # latency and recall
    python benchmarks/rematch.py summary --out RESULT           # turns' numbers as a table
    python benchmarks/rematch.py load --data DIR --tables T     # searches per second, threads and processes
    python benchmarks/rematch.py write --data DIR --tables T    # speed of adding rows

DIR is a data set made by run.py, such as target/bench/wiki-1m-1000-10-1.
"""

import argparse
import gc
import json
import multiprocessing
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from pathlib import Path

import numpy as np

import data as datasets
from engines import FUSED

ROOT = Path(__file__).resolve().parent.parent
sys.path.append(str(ROOT / "bindings" / "python"))

K = 10
DEEP = 100
# Text columns with this many values, given to rows at random.
RANDOM = {"half": 2, "tag": 10, "percent": 100, "permille": 1000}
SUBJECTS = 10
PRICES = 1000
# What searches filter on: a name, and the columns with the value each query asks for.
FILTERS = {
    "1 in 2": ("half",),
    "1 in 10": ("tag",),
    "1 in 100": ("percent",),
    "1 in 1,000": ("permille",),
    "own subject": ("subject",),
    "other subject": ("other",),
    "price below 300 of 1,000": ("price",),
    "1 in 10 and price below 300": ("tag", "price"),
}
PRICE_BELOW = 300
EFS = (16, 24, 32, 40, 48, 56, 64, 72, 80, 96, 112, 128, 160, 192, 256, 384, 512)
GOALS = (0.95, 0.97, 0.98, 0.99)


# ---- data


class Labels:
    def __init__(self, directory: Path):
        self.directory = directory
        self.data = datasets.read(directory)
        with np.load(directory / "labels.npz") as arrays:
            self.rows = {name[4:]: arrays[name] for name in arrays.files if name.startswith("row_")}
            self.queries = {name[2:]: arrays[name] for name in arrays.files if name.startswith("q_")}
            self.truth = {name[6:]: arrays[name] for name in arrays.files if name.startswith("truth_")}

    def where(self, name: str | None, i: int) -> dict:
        """The column values query `i` asks for; `price` is an upper bound."""
        if name is None:
            return {}
        wanted = {}
        for column in FILTERS[name]:
            if column == "price":
                wanted["price"] = PRICE_BELOW
            else:
                wanted["subject" if column == "other" else column] = f"v{self.queries[column][i]}"
        return wanted

    def batches(self):
        for start, vectors, _, texts in self.data.batches():
            stop = start + len(texts)
            columns = {name: [f"v{x}" for x in column[start:stop]] for name, column in self.rows.items() if name != "price"}
            columns["price"] = self.rows["price"][start:stop].tolist()
            yield start, vectors, columns, texts


def make_labels(directory: Path) -> None:
    data = datasets.read(directory)
    rng = np.random.default_rng(7)
    count = len(data.queries)
    rows = {name: rng.integers(values, size=data.rows) for name, values in RANDOM.items()}
    rows["price"] = rng.integers(PRICES, size=data.rows)
    queries = {name: rng.integers(values, size=count) for name, values in RANDOM.items()}

    # Subjects are k-means clusters of the vectors, so rows with one label lie together.
    def unit(x):
        return x / np.linalg.norm(x, axis=1, keepdims=True)

    sample = unit(np.array(data.vectors[:: max(1, data.rows // 50_000)]))
    centers = sample[rng.choice(len(sample), SUBJECTS, replace=False)]
    for _ in range(25):
        nearest = np.argmax(sample @ centers.T, axis=1)
        centers = unit(np.stack([sample[nearest == c].mean(0) if (nearest == c).any() else centers[c] for c in range(SUBJECTS)]))
    rows["subject"] = np.concatenate(
        [np.argmax(unit(np.array(data.vectors[a : a + 50_000])) @ centers.T, axis=1) for a in range(0, data.rows, 50_000)]
    )
    queries["subject"] = np.argmax(unit(data.queries) @ centers.T, axis=1)
    queries["other"] = (queries["subject"] + rng.integers(1, SUBJECTS, size=count)) % SUBJECTS

    def allowed(columns, start, stop):
        keep = np.ones((count, stop - start), bool)
        for column in columns:
            if column == "price":
                keep &= rows["price"][None, start:stop] < PRICE_BELOW
            else:
                keep &= queries[column][:, None] == rows["subject" if column == "other" else column][None, start:stop]
        return keep

    unit_queries = unit(data.queries)
    cases = {"": (), **FILTERS}
    best = {name: (np.full((count, DEEP), -np.inf, "f4"), np.full((count, DEEP), -1, "i8")) for name in cases}
    for start in range(0, data.rows, 20_000):
        stop = min(start + 20_000, data.rows)
        scores = unit_queries @ unit(np.array(data.vectors[start:stop])).T
        for name, columns in cases.items():
            old, ids = best[name]
            masked = np.where(allowed(columns, start, stop), scores, -np.inf) if columns else scores
            found = np.argpartition(-masked, DEEP, axis=1)[:, :DEEP]
            both = np.concatenate([old, np.take_along_axis(masked, found, 1)], 1)
            all_ids = np.concatenate([ids, np.where(np.isfinite(both[:, DEEP:]), found + start, -1)], 1)
            order = np.argsort(-both, axis=1, kind="stable")[:, :DEEP]
            best[name] = np.take_along_axis(both, order, 1), np.take_along_axis(all_ids, order, 1)
    arrays = {f"row_{k}": v for k, v in rows.items()} | {f"q_{k}": v for k, v in queries.items()}
    np.savez(directory / "labels.npz", **arrays, **{f"truth_{k}": v[1] for k, v in best.items()})
    for column in ("subject",):
        print(column, np.round(np.bincount(rows[column], minlength=SUBJECTS) / data.rows, 3).tolist())


# ---- engines


class ArteryDB:
    name = "arterydb"
    efforts = {"ef": EFS}
    # A hybrid search looks max(ef, FUSED) deep on both sides.
    hybrid_efforts = (64, 96)

    def __init__(self, option: str | None = None):
        self.encoding = "f16" if option == "f16" else "i8"
        self.filter_column = None if option == "f16" else option
        if option:
            self.name = "arterydb f16" if option == "f16" else f"arterydb filter_column={option}"
        self.folder = f"arterydb-{option or 'plain'}"

    def create(self, path: Path, dim: int, columns=(*RANDOM, "subject")):
        import arterydb
        import pyarrow as pa

        encoding = {"artery.encoding": self.encoding, "artery.metric": "cosine"}
        fields = [("id", pa.int64()), pa.field("vector", pa.list_(pa.float32(), dim), metadata=encoding)]
        fields += [(name, pa.string()) for name in columns] + [("price", pa.int64()), ("text", pa.string())]
        self.table = arterydb.connect(path, auto_optimize=False).create_table("bench", schema=pa.schema(fields))
        # The same words as Qdrant Edge gets: no stemming, no stop words.
        self.table.create_fts_index("text", stem=False, remove_stop_words=False)

    def add(self, start, vectors, columns, texts) -> None:
        import pyarrow as pa

        vector = pa.FixedSizeListArray.from_arrays(pa.array(vectors.reshape(-1)), vectors.shape[1])
        self.table.add(pa.table({"id": pa.array(range(start, start + len(texts))), "vector": vector, **columns, "text": texts}))

    def index(self) -> None:
        if self.filter_column:
            self.table.create_index(filter_column=self.filter_column)
        else:
            self.table.optimize()

    def clean(self) -> None:
        self.table.cleanup_old_versions(timedelta(0))

    def open(self, path: Path) -> None:
        import arterydb

        self.table = arterydb.connect(path, auto_optimize=False).open_table("bench")

    def close(self) -> None:
        self.table = None

    def search(self, k, effort, vector=None, where=None, text=None) -> list[int]:
        if text is None:
            query = self.table.search(vector)
        elif vector is None:
            query = self.table.search(text, query_type="fts")
        else:
            query = self.table.search(query_type="hybrid").vector(vector).text(text)
        if where:
            parts = [f"price < {v}" if c == "price" else f"{c} = '{v}'" for c, v in where.items()]
            query = query.where(" AND ".join(parts))
        if vector is not None:
            query = query.ef(effort if text is None else max(effort, FUSED))
        return query.select(["id"]).limit(k).to_arrow().column("id").to_pylist()

    def batch(self, k, effort, vectors) -> list:
        found = self.table.search(list(vectors)).ef(effort).select(["id"]).limit(k).to_arrow()
        return found.column("id").to_pylist()


class QdrantEdge:
    name = "qdrant-edge"
    folder = "qdrant-edge"
    # (ef, oversampling, acorn), where oversampling 0 leaves out scoring again with the original
    # vectors. Oversampling 0 did not reach 95% with these codes, and 4 was never faster than 2.
    efforts = {
        "oversampling 2": tuple((ef, 2, False) for ef in EFS),
        "acorn": tuple((ef, 2, True) for ef in (16, 64)),
    }
    # It fuses the best FUSED of each side, so scoring those again takes no oversampling.
    hybrid_efforts = ((64, 0, False), (64, 1, False), (64, 2, False), (64, 1, True))


    def __init__(self, turbo: str | None = None):
        self.turbo = turbo
        if turbo:
            self.name = self.folder = f"qdrant-edge-turbo-{turbo}"

    def create(self, path: Path, dim: int, columns=(*RANDOM, "subject")):
        import qdrant_edge as q

        self.q = q
        path.mkdir(parents=True, exist_ok=True)
        if self.turbo:
            codes = q.TurboQuantQuantizationConfig(always_ram=True, bits=getattr(q.TurboQuantBitSize, self.turbo))
        else:
            codes = q.ScalarQuantizationConfig(type=q.ScalarType.Int8, always_ram=True)
        config = q.EdgeConfig(
            vectors={"dense": q.EdgeVectorParams(size=dim, distance=q.Distance.Cosine)},
            sparse_vectors={"text": q.EdgeSparseVectorParams(modifier=q.Modifier.Idf)},
            quantization_config=codes,
        )
        self.shard = q.EdgeShard.create(str(path), config)
        for name in columns:
            self.shard.update(q.UpdateOperation.create_field_index(name, q.PayloadSchemaType.Keyword))
        self.shard.update(q.UpdateOperation.create_field_index("price", q.PayloadSchemaType.Integer))
        self._bm25()

    def _bm25(self) -> None:
        q = self.q
        self.bm25 = q.Bm25(q.Bm25Config(avg_len=60.0, stopwords=q.StopwordsSet(), stemmer=q.DisabledStemmer()))

    def add(self, start, vectors, columns, texts, flush=False) -> None:
        q = self.q
        points = [
            q.Point(
                id=start + i,
                vector={"dense": vectors[i].tolist(), "text": self.bm25.embed_document(texts[i])},
                payload={**{name: column[i] for name, column in columns.items()}, "text": texts[i]},
            )
            for i in range(len(texts))
        ]
        self.shard.update(q.UpdateOperation.upsert_points(points))
        if flush:
            self.shard.flush()

    def index(self) -> None:
        self.shard.optimize()
        self.shard.flush()

    def clean(self) -> None:
        pass

    def open(self, path: Path) -> None:
        import qdrant_edge as q

        self.q = q
        self._bm25()
        self.shard = q.EdgeShard.load(str(path))

    def close(self) -> None:
        self.shard.close()

    def _request(self, k, effort, vector, where, text):
        q = self.q
        keep = None
        if where:
            keep = q.Filter(
                must=[
                    q.FieldCondition(key=c, range=q.RangeFloat(lt=float(v)))
                    if c == "price"
                    else q.FieldCondition(key=c, match=q.MatchValue(v))
                    for c, v in where.items()
                ]
            )
        words = None if text is None else q.Query.Nearest(self.bm25.embed_query(text), using="text")
        if vector is None:
            return q.QueryRequest(query=words, limit=k, filter=keep)
        ef, rescore, acorn = effort
        params = q.SearchParams(
            hnsw_ef=ef,
            quantization=q.QuantizationSearchParams(rescore=rescore > 0, oversampling=float(rescore) or None),
            acorn=q.AcornSearchParams(enable=True) if acorn else None,
        )
        dense = q.Query.Nearest(vector.tolist(), using="dense")
        if text is None:
            return q.QueryRequest(query=dense, limit=k, filter=keep, params=params)
        parts = [
            q.Prefetch(query=dense, limit=FUSED, filter=keep, params=params),
            q.Prefetch(query=words, limit=FUSED, filter=keep),
        ]
        return q.QueryRequest(query=q.Fusion.Rrf(k=60), prefetches=parts, limit=k)

    def search(self, k, effort, vector=None, where=None, text=None) -> list[int]:
        return [point.id for point in self.shard.query(self._request(k, effort, vector, where, text))]

    def batch(self, k, effort, vectors) -> list:
        requests = [self._request(k, effort, vector, None, None) for vector in vectors]
        return [point.id for found in self.shard.query_batch(self.q.QueryBatchRequest(requests)) for point in found]


def engine_named(name: str):
    """`arterydb`, `arterydb:tag` with that filter_column, `arterydb:f16` with f16 vectors, `qdrant`, or `qdrant:Bits4` with TurboQuant codes."""
    kind, _, option = name.partition(":")
    return {"arterydb": ArteryDB, "qdrant": QdrantEdge}[kind](option or None)


# ---- measuring


def disk(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def build(directory: Path, tables: Path, name: str, index_every: int) -> dict:
    labels = Labels(directory)
    engine = engine_named(name)
    peak = [0]

    def watch():
        while True:
            peak[0] = max(peak[0], memory()["pss_anon"])
            time.sleep(0.2)

    threading.Thread(target=watch, daemon=True).start()
    path = tables / engine.folder
    shutil.rmtree(path, ignore_errors=True)
    engine.create(path, labels.data.dim)
    adding = indexing = 0.0
    waiting = 0
    for batch in labels.batches():
        if index_every and waiting >= index_every:
            start, waiting = time.perf_counter(), 0
            engine.index()
            engine.clean()
            indexing += time.perf_counter() - start
            print(f"{batch[0]:,} rows, {adding + indexing:.0f} s, {peak[0] / 1e9:.1f} GB", flush=True)
        start = time.perf_counter()
        engine.add(*batch)
        adding += time.perf_counter() - start
        waiting += len(batch[3])
    start = time.perf_counter()
    engine.index()
    indexing += time.perf_counter() - start
    done = {"engine": engine.name, "add_seconds": adding, "index_seconds": indexing, "disk_bytes": disk(path)}
    done["peak_anonymous_bytes"] = peak[0]
    engine.clean()
    engine.close()
    return done | {"clean_disk_bytes": disk(path)}


def one_pass(engine, effort, arguments) -> tuple[list[list[int]], np.ndarray]:
    found, seconds = [], np.empty(len(arguments))
    for i, each in enumerate(arguments):
        start = time.perf_counter()
        ids = engine.search(K, effort, **each)
        seconds[i] = time.perf_counter() - start
        found.append(ids)
    return found, seconds * 1000


def overlap(found, truth, k: int = K) -> float:
    wanted = [set(int(x) for x in row[:k] if x >= 0) for row in truth]
    return float(np.mean([len(set(ids[:k]) & best) / len(best) for ids, best in zip(found, wanted) if best]))


def settings(engine, arguments, truth) -> tuple[list, list]:
    """Every setting tried, and for each goal the fastest of those reaching it. Within a family that
    is the first one: one pass is too noisy to compare neighbors by time."""
    tried = []
    for family, efforts in engine.efforts.items():
        if family == "acorn" and not arguments[0]["where"]:
            continue
        previous = -1.0
        for effort in efforts:
            one_pass(engine, effort, arguments[:50])
            found, ms = one_pass(engine, effort, arguments)
            recall = overlap(found, truth)
            tried.append({"family": family, "effort": effort, "recall": recall, "p50": float(np.percentile(ms, 50))})
            # Past the last goal, or no longer getting better.
            if recall >= GOALS[-1] or (effort != efforts[0] and recall <= previous and recall < GOALS[0]):
                break
            previous = recall
    chosen = {}
    for goal in GOALS:
        first = {}
        for each in tried:
            if each["recall"] >= goal:
                first.setdefault(each["family"], each)
        if reaching := first.values():
            effort = min(reaching, key=lambda t: t["p50"])["effort"]
            chosen[str(effort)] = effort
    return tried, list(chosen.values())


def take_turns(jobs, passes: int) -> list[dict]:
    """`jobs` are (engine, effort, arguments). Every job does one pass, then every job the next, in
    the opposite order. A query counts with its median, which drops the machine's bad moments."""
    ms = [np.empty((passes, len(arguments))) for _, _, arguments in jobs]
    found = [None] * len(jobs)
    gc.collect()
    gc.disable()
    for p in range(-1, passes):
        order = range(len(jobs)) if p % 2 else reversed(range(len(jobs)))
        for j in order:
            engine, effort, arguments = jobs[j]
            ids, times = one_pass(engine, effort, arguments)
            if p >= 0:
                ms[j][p], found[j] = times, ids
    gc.enable()
    out = []
    for (engine, effort, _), times, ids in zip(jobs, ms, found):
        middle, best = np.median(times, axis=0), times.min(axis=0)
        numbers = {f"{n}{q}": float(np.percentile(x, q)) for n, x in (("p", middle), ("best_p", best)) for q in (50, 99)}
        # What one pass gave, to show how far the passes are apart.
        numbers["p50_of_passes"] = [round(float(x), 4) for x in np.percentile(times, 50, axis=1)]
        numbers["p99_of_passes"] = [round(float(x), 4) for x in np.percentile(times, 99, axis=1)]
        out.append({"engine": engine.name, "effort": effort, **numbers, "found": ids})
    return out


def fuse(vector_ids, text_ids, k: int = K) -> list[int]:
    score = {}
    for ids in (vector_ids, text_ids):
        for rank, x in enumerate(ids):
            if x >= 0:
                score[int(x)] = score.get(int(x), 0) + 1 / (60 + rank + 1)
    return sorted(score, key=lambda x: -score[x])[:k]


def turns(labels: Labels, tables: Path, names: list[str], passes: int, cases: list[str], again: bool, out: Path) -> None:
    engines = [engine_named(name) for name in names]
    for engine in engines:
        engine.open(tables / engine.folder)
    count = len(labels.data.queries)
    result = json.loads(out.read_text()) if out.exists() else {}
    for case in cases:
        kind, _, name = case.partition(": ")
        name = name or None
        arguments = [{"vector": labels.data.queries[i], "where": labels.where(name, i)} for i in range(count)]
        truth = labels.truth[name or ""]
        # An index with filter links is only another table when the filter is on that column.
        column = "subject" if name and "subject" in name else FILTERS[name][0] if name and len(FILTERS[name]) == 1 else None
        taking = [e for e in engines if getattr(e, "filter_column", None) in (None, column)]
        jobs, tried = [], {}
        if kind == "hybrid":
            arguments = [{**a, "text": text} for a, text in zip(arguments, labels.data.query_texts)]
            jobs = [(e, effort, arguments) for e in taking for effort in e.hybrid_efforts if name or effort != (64, 1, True)]
        elif again:
            tried, by_name = result[case]["tried"], {e.name: e for e in taking}
            before = result[case]["runs"][0]
            jobs = [(by_name[j["engine"]], j["effort"], arguments) for j in before if j["engine"] in by_name]
        else:
            for engine in taking:
                tried[engine.name], chosen = settings(engine, arguments, truth)
                jobs += [(engine, effort, arguments) for effort in chosen]
        measured = take_turns(jobs, passes)
        own_text = {}
        for job, (engine, _, given) in zip(measured, jobs):
            if kind == "hybrid":
                # What fusing the exact nearest rows with the engine's own text ranking gives.
                if engine.name not in own_text:
                    own_text[engine.name] = [engine.search(DEEP, None, where=a["where"], text=a["text"]) for a in given]
                deep = max(job["effort"], FUSED) if isinstance(engine, ArteryDB) else FUSED
                exact = [fuse(best[:deep], ids[:deep]) for best, ids in zip(truth, own_text[engine.name])]
                job["recall"] = overlap(job.pop("found"), exact)
            else:
                job["recall"] = overlap(job.pop("found"), truth)
            print(
                f"{case:42s} {job['engine']:34s} {str(job['effort']):18s} recall {job['recall']:.4f} "
                f"p50 {job['p50']:.3f} p99 {job['p99']:.3f} | best {job['best_p50']:.3f} {job['best_p99']:.3f}",
                flush=True,
            )
        if len(own_text) > 1:
            first, *rest = own_text.values()
            print(f"  text halves agree on {np.mean([overlap(first, [np.array(r) for r in x]) for x in rest]):.3f}", flush=True)
        runs = result[case]["runs"] if again else []
        result[case] = {"runs": [*runs, measured], "tried": tried}
        out.write_text(json.dumps(result, indent=1) + "\n")


def summary(result: dict) -> str:
    """For each kind of search and goal, the fastest setting of each engine that reaches it."""
    lines = [
        "Milliseconds, p50 / p99, and the recall behind them. *Lead* is Qdrant Edge's time divided by ArteryDB's,",
        "p50 / p99: above 1, ArteryDB is faster.",
        "",
        "| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for case, runs in ((case, each["runs"]) for case, each in result.items()):
        settings_ = {}
        for job in (job for run in runs for job in run):
            settings_.setdefault((job["engine"], str(job["effort"])), []).append(job)
        measured = [
            (name, {key: float(np.mean([job[key] for job in jobs])) for key in ("p50", "p99", "recall")})
            for (name, _), jobs in settings_.items()
        ]
        for goal in GOALS:
            kinds = {"plain": [], "linked": [], "qdrant": []}
            for name, numbers in measured:
                kind = "qdrant" if name.startswith("qdrant") else "linked" if "filter_column" in name else "plain"
                if numbers["recall"] >= goal:
                    kinds[kind].append(numbers)
            best = {kind: min(each, key=lambda n: n["p50"]) if each else None for kind, each in kinds.items()}
            if not any(best.values()):
                continue
            cells = []
            for kind in ("qdrant", "plain", "linked"):
                numbers, theirs = best[kind], best["qdrant"]
                reached = f"{numbers['p50']:.2f} / {numbers['p99']:.2f} ({numbers['recall']:.3f})" if numbers else "not reached"
                measured_here = kind != "linked" or any("filter_column" in name for name, _ in measured)
                cells.append(reached if measured_here else "")
                if kind != "qdrant":
                    cells.append(" / ".join(f"{theirs[key] / numbers[key]:.1f}" for key in ("p50", "p99")) if numbers and theirs else "")
            lines.append(f"| {case} | {goal} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def memory() -> dict:
    fields = (line.split() for line in Path("/proc/self/smaps_rollup").read_text().splitlines()[1:])
    return {f[0][:-1].lower(): int(f[1]) * 1024 for f in fields if f[0] in ("Rss:", "Pss:", "Pss_Anon:")}


def _loader(name, path, directory, kind, effort, threads, seconds, ready, go, results):
    labels = Labels(directory)
    engine = engine_named(name)
    engine.open(path)
    filtered = kind != "vector"
    arguments = [
        {
            "vector": labels.data.queries[i],
            "where": labels.where("1 in 10" if filtered else None, i),
            **({"text": labels.data.query_texts[i]} if kind == "hybrid" else {}),
        }
        for i in range(len(labels.data.queries))
    ]
    if kind == "batch":
        arguments = [labels.data.queries[i : i + 100] for i in range(0, 1000, 100)]
        for each in arguments:
            engine.batch(K, effort, each)
    else:
        one_pass(engine, effort, arguments)
    ready.wait()
    go.wait()
    end = time.perf_counter() + seconds
    taken = [[] for _ in range(threads)]

    def run(t):
        i = (t * 137 + os.getpid()) % len(arguments)
        while (start := time.perf_counter()) < end:
            if kind == "batch":
                engine.batch(K, effort, arguments[i])
            else:
                engine.search(K, effort, **arguments[i])
            taken[t].append(time.perf_counter() - start)
            i = (i + 1) % len(arguments)

    workers = [threading.Thread(target=run, args=(t,)) for t in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    results.put(([x for each in taken for x in each], memory()))


def load(labels: Labels, tables: Path, jobs: list[tuple], shapes: list[tuple], rounds: int, seconds: float, out: Path) -> None:
    """`jobs` are (engine, kind, effort) and `shapes` (processes, threads in each)."""
    context = multiprocessing.get_context("spawn")
    result = []
    for r in range(rounds):
        for processes, threads in shapes:
            for name, kind, effort in jobs if r % 2 else jobs[::-1]:
                engine = engine_named(name)
                paths = [tables / engine.folder] * processes
                if isinstance(engine, QdrantEdge) and processes > 1:
                    # Its files are locked by the first process, so every other needs a copy.
                    paths = [tables / f"{engine.folder}-copy{i}" if i else tables / engine.folder for i in range(processes)]
                    for path in paths[1:]:
                        if not path.exists():
                            shutil.copytree(paths[0], path)
                ready, go, results = context.Barrier(processes + 1), context.Event(), context.Queue()
                started = [
                    context.Process(
                        target=_loader, args=(name, p, labels.directory, kind, effort, threads, seconds, ready, go, results)
                    )
                    for p in paths
                ]
                for process in started:
                    process.start()
                ready.wait(300)
                go.set()
                done = [results.get(timeout=seconds + 120) for _ in started]
                for process in started:
                    process.join()
                ms = np.concatenate([d[0] for d in done]) * 1000
                each = 100 if kind == "batch" else 1
                row = {
                    "engine": engine.name, "kind": kind, "effort": effort, "round": r, "processes": processes, "threads": threads,
                    "per_second": len(ms) * each / seconds, "p50": float(np.percentile(ms, 50)), "p99": float(np.percentile(ms, 99)),
                    "pss_bytes": sum(d[1]["pss"] for d in done),
                }  # fmt: skip
                result.append(row)
                print({k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()}, flush=True)
                out.write_text(json.dumps(result, indent=1) + "\n")


def write(labels: Labels, tables: Path, names: list[str], rounds: int, out: Path) -> None:
    """Adding rows to an empty table, in calls of 1, 100, 1,000 and 10,000 rows; `+flush` makes Qdrant
    Edge flush after every call, which ArteryDB always does. Then searching rows not indexed yet."""
    _, vectors, columns, texts = next(labels.batches())
    result = []
    for r in range(rounds):
        for size, calls in ((1, 1000), (100, 100), (1000, 20), (10_000, 2)):
            for name in names if r % 2 else names[::-1]:
                engine = engine_named(name.removesuffix("+flush"))
                path = tables / "writing"
                shutil.rmtree(path, ignore_errors=True)
                engine.create(path, labels.data.dim)
                seconds = []
                more = {"flush": True} if name.endswith("+flush") else {}
                for c in range(calls):
                    part = slice(c * size, (c + 1) * size)
                    batch = (part.start, vectors[part], {n: x[part] for n, x in columns.items()}, texts[part])
                    start = time.perf_counter()
                    engine.add(*batch, **more)
                    seconds.append(time.perf_counter() - start)
                row = {
                    "engine": name, "rows_per_call": size, "round": r, "rows_per_second": size * calls / sum(seconds),
                    "p50": float(np.percentile(seconds, 50)) * 1000, "p99": float(np.percentile(seconds, 99)) * 1000,
                }  # fmt: skip
                effort = 64 if name.startswith("arterydb") else (64, 2, False)
                queries = [{"vector": labels.data.queries[i], "where": None} for i in range(200)]
                start = time.perf_counter()
                engine.search(K, effort, **queries[0])
                row["first_search"] = (time.perf_counter() - start) * 1000
                row["search_p50"] = float(np.percentile(one_pass(engine, effort, queries)[1], 50))
                engine.close()
                shutil.rmtree(path)
                result.append(row)
                print({k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()}, flush=True)
                out.write_text(json.dumps(result, indent=1) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=("labels", "build", "turns", "summary", "load", "write"))
    parser.add_argument("--data", type=Path)
    parser.add_argument("--tables", type=Path)
    parser.add_argument("--engines", default="arterydb,arterydb:tag,arterydb:subject,qdrant", help="comma-separated, see engine_named")
    parser.add_argument("--index-every", type=int, default=0, help="for build: rows to add before indexing, for what does not fit in memory")
    parser.add_argument("--cases", help="for turns, separated by ';', such as 'vector;filtered: 1 in 10;hybrid'")
    parser.add_argument("--passes", type=int, default=9)
    parser.add_argument("--again", action="store_true", help="for turns: another run at the settings the first one in --out chose")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=4)
    parser.add_argument("--jobs", help='for load, as JSON: [["arterydb", "vector", 72], ["qdrant", "vector", [64, 2, false]]]')
    parser.add_argument("--shapes", default="1x1,1x2,1x4,2x1,4x1", help="for load: processes x threads")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.step == "summary":
        return print(summary(json.loads(options.out.read_text())))
    if options.step == "labels":
        return make_labels(options.data)
    labels, names = Labels(options.data), options.engines.split(",")
    if options.step == "build":
        # Each in its own process, so one's memory is not in the way of the next.
        done = json.loads(options.out.read_text()) if options.out and options.out.exists() else []
        for name in names:
            with ProcessPoolExecutor(1, multiprocessing.get_context("spawn")) as pool:
                done.append(pool.submit(build, options.data, options.tables, name, options.index_every).result())
            print(done[-1], flush=True)
            if options.out:
                options.out.write_text(json.dumps(done, indent=1) + "\n")
    elif options.step == "turns":
        every = ["vector", *(f"filtered: {name}" for name in FILTERS), "hybrid", "hybrid: 1 in 10", "hybrid: own subject"]
        turns(labels, options.tables, names, options.passes, options.cases.split(";") if options.cases else every, options.again, options.out)
    elif options.step == "load":
        shapes = [tuple(map(int, shape.split("x"))) for shape in options.shapes.split(",")]
        load(labels, options.tables, json.loads(options.jobs), shapes, options.rounds, options.seconds, options.out)
    else:
        write(labels, options.tables, names, options.rounds, options.out)


if __name__ == "__main__":
    main()
