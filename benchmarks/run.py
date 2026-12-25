#!/usr/bin/env python3
"""Measures ArteryDB beside LanceDB, USearch and Qdrant Edge. See README.md.

    python benchmarks/run.py                      # 99,000 Wikipedia passages, a few minutes per engine
    python benchmarks/run.py --data wiki-1m       # 999,000, the size the README's targets are about
"""

import argparse
import datetime
import importlib
import json
import os
import platform
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

import data as datasets
from engines import ENGINES, version

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.append(str(ROOT / "bindings" / "python"))

GOAL_RECALL = 0.95
# Passes over the queries for a reported latency. Each query counts with its median, so the p99 shows
# the engine's slow queries and not the machine's bad moments.
PASSES = 5
# From "Design Targets" in the repository README: milliseconds, except memory.
TARGETS = {
    "vector p50": 0.5,
    "vector p99": 1.0,
    "hybrid p99": 1.0,
    "cold open": 2.0,
    "cold first result": 2.0,
    "memory": 1.2,
}


def _arguments(data, kind: str, i: int) -> dict:
    where = datasets.tag(data.query_tags[i]) if kind != "vector" else None
    text = data.query_texts[i] if kind == "hybrid" else None
    return {"vector": data.queries[i], "where": where, "text": text}


def _recall(found: list[list[int]], truth: np.ndarray, k: int) -> float:
    return sum(len(set(ids) & set(map(int, best))) for ids, best in zip(found, truth[:, :k])) / (len(found) * k)


def _pass(engine, data, kind: str, effort, k: int, count: int) -> tuple[list[list[int]], np.ndarray]:
    arguments = [_arguments(data, kind, i) for i in range(count)]
    found, seconds = [], np.empty(count)
    for i, each in enumerate(arguments):
        start = time.perf_counter()
        ids = engine.search(k, effort, **each)
        seconds[i] = time.perf_counter() - start
        found.append(ids)
    return found, seconds * 1000


def _latencies(engine, data, kind: str, effort, k: int) -> dict:
    passes = [_pass(engine, data, kind, effort, k, len(data.queries))[1] for _ in range(PASSES)]
    return _percentiles(np.median(passes, axis=0))


def _measure(engine, data, k: int) -> dict:
    """Each kind of query at the cheapest effort that reaches the goal, plus every effort tried."""
    count = len(data.queries)
    out = {}
    # Filtered search is tuned first because hybrid search reuses its effort: fused rankings have no
    # exact answer to be compared with, but their vector half does.
    for kind in engine.kinds:
        if kind == "hybrid":
            effort = out["filtered"]["effort"]
            _pass(engine, data, kind, effort, k, min(count, 100))
            out[kind] = {"effort": effort, "recall": None, **_latencies(engine, data, kind, effort, k)}
            continue
        truth = data.nearest if kind == "vector" else data.nearest_tagged
        sweep = []
        for effort in engine.efforts:
            _pass(engine, data, kind, effort, k, min(count, 100))
            found, ms = _pass(engine, data, kind, effort, k, count)
            sweep.append({"effort": effort, "recall": _recall(found, truth, k), **_percentiles(ms)})
            if sweep[-1]["recall"] >= GOAL_RECALL:
                break
        out[kind] = {**sweep[-1], **_latencies(engine, data, kind, sweep[-1]["effort"], k), "sweep": sweep}
    return out


def _percentiles(ms: np.ndarray) -> dict:
    return {"p50": float(np.percentile(ms, 50)), "p99": float(np.percentile(ms, 99))}


def _files(path: Path) -> list[Path]:
    return [p for p in path.rglob("*") if p.is_file()]


def _size(path: Path) -> int:
    return sum(p.stat().st_size for p in _files(path))


def _evict(path: Path) -> None:
    """Drops the files from the page cache, so a cold start reads the disk."""
    if hasattr(os, "posix_fadvise"):
        for file in _files(path):
            with open(file, "rb") as handle:
                os.fsync(handle.fileno())
                os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def _resident() -> int:
    if sys.platform == "linux":
        return int(Path("/proc/self/statm").read_text().split()[1]) * resource.getpagesize()
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def worker(step: str, name: str, data_directory: Path, path: Path, k: int) -> dict:
    """One step for one engine, alone in its process."""
    engine = ENGINES[name]()
    data = datasets.read(data_directory)
    # Before anything is measured, so an engine's code counts as neither its open time nor its memory.
    importlib.import_module(engine.module)
    if step == "build":
        start = time.perf_counter()
        engine.build(path, data)
        built = {"build_seconds": time.perf_counter() - start, "disk_bytes": _size(path)}
        if hasattr(engine, "clean"):
            engine.clean(path)
        return built | {"clean_disk_bytes": _size(path)}
    if step == "cold":
        first = _arguments(data, "vector", 0)
        start = time.perf_counter()
        engine.open(path)
        opened = time.perf_counter()
        engine.search(k, engine.efforts[0], **first)
        done = time.perf_counter()
        return {"open_ms": (opened - start) * 1000, "first_result_ms": (done - start) * 1000}
    before = _resident()
    engine.open(path)
    result = {"queries": _measure(engine, data, k)}
    # Includes mapped pages the searches touched, for engines that map their files.
    result["resident_bytes"] = max(_resident() - before, 0)
    return result


def _run_worker(step: str, name: str, data_directory: Path, path: Path, k: int) -> dict:
    command = [sys.executable, __file__, "--worker", step, name, str(data_directory), str(path), "--k", str(k)]
    done = subprocess.run(command, stdout=subprocess.PIPE, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"{name} {step} failed")
    return json.loads(done.stdout.splitlines()[-1])


def bench(name: str, data_directory: Path, work: Path, k: int, cold_runs: int, reuse: bool) -> dict:
    # Beside the data and named after it, so `reuse` never searches another data set's index.
    path = work / f"{name}-{data_directory.name}"
    result = {"engine": name, "index": ENGINES[name].index, "version": version(ENGINES[name])}
    built = path.with_suffix(".json")
    try:
        if not (reuse and built.exists()):
            print(f"{name}: building", file=sys.stderr, flush=True)
            built.unlink(missing_ok=True)
            shutil.rmtree(path, ignore_errors=True)
            built.write_text(json.dumps(_run_worker("build", name, data_directory, path, k)))
        result |= json.loads(built.read_text())
        print(f"{name}: searching", file=sys.stderr, flush=True)
        cold = []
        for _ in range(cold_runs):
            _evict(path)
            cold.append(_run_worker("cold", name, data_directory, path, k))
        for key in ("open_ms", "first_result_ms"):
            result[key] = float(np.median([run[key] for run in cold]))
        result |= _run_worker("search", name, data_directory, path, k)
    except RuntimeError as error:
        result["error"] = str(error)
        print(error, file=sys.stderr)
    if not reuse:
        shutil.rmtree(path, ignore_errors=True)
        built.unlink(missing_ok=True)
    return result


def _cpu() -> str:
    if sys.platform == "linux":
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.partition(":")[2].strip()
    return platform.processor() or platform.machine()


def _latency(result: dict, kind: str) -> list[str]:
    row = result["queries"].get(kind)
    if row is None:
        return ["n/a", "n/a", "n/a"]
    recall = "" if row["recall"] is None else f"{row['recall']:.3f}"
    if row["recall"] is not None and row["recall"] < GOAL_RECALL:
        recall += " (short)"
    return [f"{row['p50']:.2f}", f"{row['p99']:.2f}", recall]


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(row) + " |" for row in [header, ["---"] * len(header), *rows]]


def report(run: dict) -> str:
    setup = run["setup"]
    raw = setup["rows"] * setup["dim"]
    good = [r for r in run["results"] if "error" not in r]
    lines = [
        f"# {setup['data']}: {setup['rows']:,} rows, {setup['dim']} dimensions",
        "",
        f"{setup['date']}, {setup['cpu']}, {setup['cores']} cores, {setup['system']}, commit {setup['commit']}. "
        f"{setup['queries']} queries, one at a time, top {setup['k']}. Milliseconds unless noted.",
        "",
        f"Each engine runs at its cheapest setting that reaches {GOAL_RECALL:.0%} recall; *(short)* marks one that never does.",
        "",
    ]
    header = ["Engine", "Index", "Vector p50", "p99", "Recall", "Filtered p50", "p99", "Recall", "Hybrid p50", "p99"]
    lines += _table(
        header,
        [
            [f"{r['engine']} {r['version']}", r["index"], *_latency(r, "vector"), *_latency(r, "filtered"), *_latency(r, "hybrid")[:2]]
            for r in good
        ],
    )
    lines += ["", *_table(
        ["Engine", "Open", "Open and first result", "Build (s)", "Disk (GB)", "Without old versions", "Resident (GB)", "Resident / raw int8"],
        [
            [
                r["engine"],
                f"{r['open_ms']:.1f}",
                f"{r['first_result_ms']:.1f}",
                f"{r['build_seconds']:.0f}",
                f"{r['disk_bytes'] / 1e9:.2f}",
                f"{r['clean_disk_bytes'] / 1e9:.2f}",
                f"{r['resident_bytes'] / 1e9:.2f}",
                f"{r['resident_bytes'] / raw:.2f}",
            ]
            for r in good
        ],
    )]
    lines += [f"\n{r['engine']}: {r['error']}" for r in run["results"] if "error" in r]
    ours = next((r for r in good if r["engine"] == "arterydb"), None)
    if ours is not None:
        measured = {
            "vector p50": ours["queries"]["vector"]["p50"],
            "vector p99": ours["queries"]["vector"]["p99"],
            "hybrid p99": ours["queries"]["hybrid"]["p99"],
            "cold open": ours["open_ms"],
            "cold first result": ours["first_result_ms"],
            "memory": ours["resident_bytes"] / raw,
        }
        rows = [
            [name, f"< {target}", f"{measured[name]:.2f}", "met" if measured[name] < target else "**missed**"]
            for name, target in TARGETS.items()
        ]
        lines += ["", "## ArteryDB against the README's targets", ""]
        if setup["rows"] < 990_000 or setup["dim"] < 768:
            lines += ["The targets are for 1,000,000 rows of 768 dimensions. This run is smaller, so a *met* here proves little.", ""]
        lines += _table(["Target", "Goal", "Measured", ""], rows)
    return "\n".join(lines) + "\n"


def _commit() -> str:
    done = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True, text=True)
    return done.stdout.strip() or "unknown"


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark ArteryDB against other embedded engines.")
    parser.add_argument("--data", choices=datasets.SOURCES, default="wiki-100k")
    parser.add_argument("--rows", type=int, default=100_000, help="for --data synthetic")
    parser.add_argument("--dim", type=int, default=768, help="for --data synthetic")
    parser.add_argument("--queries", type=int, default=1000)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--engines", default=",".join(ENGINES), help="comma-separated: " + ", ".join(ENGINES))
    parser.add_argument("--cold-runs", type=int, default=5)
    parser.add_argument("--reuse", action="store_true", help="keep built indexes, and search kept ones without building")
    parser.add_argument("--work", type=Path, default=ROOT / "target" / "bench", help="where data and indexes go")
    parser.add_argument("--out", type=Path, help="write PATH.json and PATH.md as well as printing")
    parser.add_argument("--worker", nargs=4, metavar=("STEP", "ENGINE", "DATA", "INDEX"), help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.worker:
        step, name, data_directory, path = options.worker
        print(json.dumps(worker(step, name, Path(data_directory), Path(path), options.k)))
        return
    names = options.engines.split(",")
    if unknown := set(names) - set(ENGINES):
        parser.error(f"unknown engines: {', '.join(sorted(unknown))}")

    print("preparing data", file=sys.stderr, flush=True)
    data = datasets.load(
        options.work, options.data, options.rows, options.dim, options.queries, options.k, options.seed
    )
    run = {
        "setup": {
            "date": datetime.date.today().isoformat(),
            "commit": _commit(),
            "cpu": _cpu(),
            "cores": os.cpu_count(),
            "system": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}",
            "rows": data.rows,
            "dim": data.dim,
            **{key: getattr(options, key) for key in ("data", "queries", "k", "seed")},
        },
        "results": [bench(name, data.directory, options.work, options.k, options.cold_runs, options.reuse) for name in names],
    }
    text = report(run)
    if options.out:
        options.out.parent.mkdir(parents=True, exist_ok=True)
        options.out.with_suffix(".json").write_text(json.dumps(run, indent=1) + "\n")
        options.out.with_suffix(".md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
