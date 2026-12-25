"""Spreads a batch of searches over the cores."""

import os
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# The most searches one thread does in one go.
_PART = 25

_workers: ThreadPoolExecutor | None = None
_starting = threading.Lock()


def _after_fork_in_child() -> None:
    global _workers, _starting
    _workers = None  # its threads are the parent's
    _starting = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


def _cores() -> int:
    return len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1


def in_parts(run: Callable[[Sequence], Any], items: Sequence) -> list:
    """What `run` returns for each part of `items`, in order. All callers share one thread for each core."""
    global _workers
    cores = _cores()
    size = min(_PART, -(-len(items) // cores))
    parts = [items[i : i + size] for i in range(0, len(items), size)]
    if len(parts) == 1:
        return [run(items)]
    with _starting:
        if _workers is None:
            _workers = ThreadPoolExecutor(cores, "arterydb")
        workers = _workers
    futures = []
    try:
        try:
            for part in parts:
                futures.append(workers.submit(run, part))
        except RuntimeError:  # Python is shutting down
            return [run(items)]
        return [future.result() for future in futures]
    finally:
        for future in futures:
            future.cancel()
