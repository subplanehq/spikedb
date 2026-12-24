"""The benchmark's rows, queries and exact answers, all from one seed, so every machine gets the same.

Real embeddings lie near a surface of far fewer dimensions than they have, and in clusters. These do
too: a mixture of Gaussians in 32 dimensions, projected up, with a little noise, scaled to length 1.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

VERSION = 1
LATENT = 32
CLUSTERS = 1000
TAGS = 10
WORDS = 20_000
WORDS_PER_ROW = 30
BATCH = 20_000


@dataclass
class Data:
    vectors: np.ndarray
    tags: np.ndarray
    words: np.ndarray
    queries: np.ndarray
    query_tags: np.ndarray
    query_words: np.ndarray
    nearest: np.ndarray
    nearest_tagged: np.ndarray

    @property
    def rows(self) -> int:
        return len(self.vectors)

    @property
    def dim(self) -> int:
        return self.vectors.shape[1]

    def batches(self):
        """(first row, vectors, tags, texts) for each slice of the rows."""
        for start in range(0, self.rows, BATCH):
            stop = min(start + BATCH, self.rows)
            texts = [text(row) for row in self.words[start:stop]]
            yield start, np.array(self.vectors[start:stop]), [tag(t) for t in self.tags[start:stop]], texts


def tag(number: int) -> str:
    return f"tag{number}"


def text(words: np.ndarray) -> str:
    return " ".join(f"w{word}" for word in words)


def _vectors(rng, count: int, centers: np.ndarray, up: np.ndarray) -> np.ndarray:
    latent = centers[rng.integers(len(centers), size=count)] + rng.normal(0, 0.6, (count, LATENT)).astype("f4")
    out = latent @ up + rng.normal(0, 0.05, (count, up.shape[1])).astype("f4")
    return out / np.linalg.norm(out, axis=1, keepdims=True)


def _words(rng, shape) -> np.ndarray:
    # Zipf-like frequencies, as in natural language: word n turns up in proportion to 1 / (n + 10).
    weight = np.cumsum(1 / (np.arange(WORDS) + 10))
    return np.searchsorted(weight / weight[-1], rng.random(shape)).astype("i4")


def _nearest(vectors, queries, k: int, allowed=None) -> np.ndarray:
    """Exact top k by L2, which on unit vectors is the order of the dot product."""
    best = np.full((len(queries), k), -np.inf, "f4")
    ids = np.full((len(queries), k), -1, "i8")
    for start in range(0, len(vectors), BATCH):
        scores = queries @ np.array(vectors[start : start + BATCH]).T
        if allowed is not None:
            scores[~allowed(start, start + scores.shape[1])] = -np.inf
        found = np.argpartition(-scores, k, axis=1)[:, :k]
        both = np.concatenate([best, np.take_along_axis(scores, found, 1)], 1)
        both_ids = np.concatenate([ids, found + start], 1)
        order = np.argsort(-both, axis=1, kind="stable")[:, :k]
        best, ids = np.take_along_axis(both, order, 1), np.take_along_axis(both_ids, order, 1)
    return ids


def _generate(directory: Path, rows: int, dim: int, queries: int, k: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    centers = rng.normal(0, 1, (CLUSTERS, LATENT)).astype("f4")
    up = np.linalg.qr(rng.normal(0, 1, (dim, LATENT)))[0].T.astype("f4")
    vectors = np.lib.format.open_memmap(directory / "vectors.npy", "w+", "f4", (rows, dim))
    for start in range(0, rows, BATCH):
        vectors[start : start + BATCH] = _vectors(rng, min(BATCH, rows - start), centers, up)
    vectors.flush()
    tags = rng.integers(TAGS, size=rows).astype("i4")
    query_vectors = _vectors(rng, queries, centers, up)
    query_tags = rng.integers(TAGS, size=queries).astype("i4")
    arrays = {
        "tags": tags,
        "words": _words(rng, (rows, WORDS_PER_ROW)),
        "queries": query_vectors,
        "query_tags": query_tags,
        "query_words": _words(rng, (queries, 3)),
        "nearest": _nearest(vectors, query_vectors, k),
        "nearest_tagged": _nearest(
            vectors, query_vectors, k, lambda start, stop: query_tags[:, None] == tags[None, start:stop]
        ),
    }
    for name, array in arrays.items():
        np.save(directory / f"{name}.npy", array)


def load(root: Path, rows: int, dim: int, queries: int, k: int, seed: int) -> tuple[Path, Data]:
    """The data set's directory and contents, generated on first use."""
    recipe = {"version": VERSION, "rows": rows, "dim": dim, "queries": queries, "k": k, "seed": seed}
    directory = root / f"synthetic-{rows}x{dim}-q{queries}-k{k}-s{seed}"
    marker = directory / "recipe.json"
    if not marker.exists() or json.loads(marker.read_text()) != recipe:
        directory.mkdir(parents=True, exist_ok=True)
        marker.unlink(missing_ok=True)
        _generate(directory, rows, dim, queries, k, seed)
        marker.write_text(json.dumps(recipe))
    return directory, read(directory)


def read(directory: Path) -> Data:
    names = ("tags", "words", "queries", "query_tags", "query_words", "nearest", "nearest_tagged")
    arrays = {name: np.load(directory / f"{name}.npy") for name in names}
    return Data(vectors=np.load(directory / "vectors.npy", mmap_mode="r"), **arrays)
