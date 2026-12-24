"""Real text that every Python install carries, and embeddings that need no model or download.

An embedding adds up a fixed random direction for each word, weighted down for common words. Texts
sharing words are therefore near each other, and texts on one subject cluster, as with a real model.
"""

import ast
import functools
import hashlib
import math
import re
import sysconfig
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import numpy as np

DIM = 256
_WORD = re.compile(r"[a-z]+")


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


@functools.cache
def _direction(word: str) -> np.ndarray:
    seed = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest())
    return np.random.default_rng(seed).normal(size=DIM).astype("float32")


class Embedder:
    def __init__(self, texts: Iterable[str]):
        texts = list(texts)
        self._seen = Counter(word for text in texts for word in set(words(text)))
        self._texts = len(texts)

    def __call__(self, text: str) -> np.ndarray:
        total = np.full(DIM, 1e-3, dtype="float32")
        for word, count in Counter(words(text)).items():
            total += _direction(word) * (math.log(1 + self._texts / (1 + self._seen[word])) * math.sqrt(count))
        return total / np.linalg.norm(total)


@functools.cache
def reference_chunks() -> list[dict]:
    """The Python language reference, as overlapping passages of 60 words."""
    from pydoc_data.topics import topics

    chunks = []
    for source, text in sorted(topics.items()):
        tokens = text.split()
        for page, start in enumerate(range(0, len(tokens), 45)):
            chunks.append({"source": source, "page": page, "text": " ".join(tokens[start : start + 60])})
    return chunks


@functools.cache
def functions() -> list[dict]:
    """Every documented function and method in the top level of the standard library, with its source."""
    found = []
    for path in sorted(Path(sysconfig.get_path("stdlib")).glob("*.py")):
        source = path.read_text("utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef) and (doc := ast.get_docstring(node)):
                code = "\n".join(source.splitlines()[node.lineno - 1 : node.end_lineno])
                found.append({"path": path.name, "name": node.name, "line": node.lineno, "doc": doc, "code": code})
    return found


def nearest(vectors: np.ndarray, query: np.ndarray, k: int, metric: str = "cosine", allowed=None) -> list[int]:
    """The exact answer: positions of the `k` nearest rows, among those where `allowed` is true."""
    if metric == "l2":
        distances = ((vectors - query) ** 2).sum(axis=1)
    else:
        distances = -(vectors @ query)
        if metric == "cosine":
            distances = distances / np.linalg.norm(vectors, axis=1)
    if allowed is not None:
        distances = np.where(allowed, distances, np.inf)
        k = min(k, int(allowed.sum()))
    return np.argsort(distances, kind="stable")[:k].tolist()


def recall(found: list[list[int]], exact: list[list[int]]) -> float:
    return sum(len(set(a) & set(b)) for a, b in zip(found, exact, strict=True)) / sum(map(len, exact))
