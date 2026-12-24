"""The benchmark's rows, queries and exact answers.

`wiki-1m` and `wiki-100k` are real: passages of English Wikipedia with the embeddings Cohere made of
them, as published for Qdrant's vector-db-benchmark. 1,000 passages are held out as queries, each
giving its vector and its article's title. `synthetic` needs no download: vectors clustered near a
32-dimensional surface, as embeddings are, and words with natural-language frequencies.

Every row also gets one of ten tags at random. All random choices come from one seed.
"""

import hashlib
import json
import shutil
import sys
import tarfile
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

VERSION = 2
TAGS = 10
BATCH = 20_000

_URL = "https://storage.googleapis.com/ann-filtered-benchmark/datasets/"
# Name in the bucket and SHA-256 of the archive.
WIKI = {
    "wiki-100k": ("cohere-wiki-100k-no-filters", "6fd59b125ff9326bab10d572c125a3ebbf79be16c74ed9163385fea4139446ae"),
    "wiki-1m": ("cohere-wiki-1m", "4e4e128ade8a125e44dfc9bd41a38130a596a38e9bdc629a9caeaaeacf1eb432"),
}

SOURCES = (*WIKI, "synthetic")

_LATENT = 32
_CLUSTERS = 1000
_WORDS = 20_000
_WORDS_PER_ROW = 30


@dataclass
class Data:
    directory: Path
    vectors: np.ndarray
    tags: np.ndarray
    queries: np.ndarray
    query_tags: np.ndarray
    query_texts: list[str]
    nearest: np.ndarray
    nearest_tagged: np.ndarray

    @property
    def rows(self) -> int:
        return len(self.vectors)

    @property
    def dim(self) -> int:
        return self.vectors.shape[1]

    def batches(self) -> Iterator[tuple[int, np.ndarray, list[str], list[str]]]:
        """(first row, vectors, tags, texts) for each slice of the rows."""
        for start in range(0, self.rows, BATCH):
            stop = min(start + BATCH, self.rows)
            texts = json.loads(_texts(self.directory, start).read_text())
            yield start, np.array(self.vectors[start:stop]), [tag(t) for t in self.tags[start:stop]], texts


def tag(number: int) -> str:
    return f"tag{number}"


def _texts(directory: Path, start: int) -> Path:
    return directory / f"texts-{start:08}.json"


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def _nearest(vectors: np.ndarray, queries: np.ndarray, k: int, allowed=None) -> np.ndarray:
    """The exact top k by cosine."""
    queries = _unit(queries)
    best = np.full((len(queries), k), -np.inf, "f4")
    ids = np.full((len(queries), k), -1, "i8")
    for start in range(0, len(vectors), BATCH):
        scores = queries @ _unit(np.array(vectors[start : start + BATCH])).T
        if allowed is not None:
            scores[~allowed(start, start + scores.shape[1])] = -np.inf
        found = np.argpartition(-scores, k, axis=1)[:, :k]
        both = np.concatenate([best, np.take_along_axis(scores, found, 1)], 1)
        both_ids = np.concatenate([ids, found + start], 1)
        order = np.argsort(-both, axis=1, kind="stable")[:, :k]
        best, ids = np.take_along_axis(both, order, 1), np.take_along_axis(both_ids, order, 1)
    return ids


def _create_vectors(directory: Path, rows: int, dim: int) -> np.memmap:
    return np.lib.format.open_memmap(directory / "vectors.npy", "w+", "f4", (rows, dim))


def _download(source: str, directory: Path) -> Path:
    """The unpacked archive, checked against its hash."""
    name, expected = WIKI[source]
    unpacked = directory / "download"
    shutil.rmtree(unpacked, ignore_errors=True)
    unpacked.mkdir(parents=True)
    archive = directory / f"{name}.tgz"
    print(f"downloading {_URL}{name}.tgz", file=sys.stderr, flush=True)
    urllib.request.urlretrieve(f"{_URL}{name}.tgz", archive)
    with open(archive, "rb") as file:
        if (found := hashlib.file_digest(file, "sha256").hexdigest()) != expected:
            raise RuntimeError(f"{archive} has SHA-256 {found}, expected {expected}")
    with tarfile.open(archive) as tar:
        tar.extractall(unpacked, filter="data")
    archive.unlink()
    return unpacked


def _wiki(source: str, directory: Path, queries: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    unpacked = _download(source, directory)
    published = np.load(unpacked / "vectors.npy", mmap_mode="r")
    held_out = np.arange(queries) * (len(published) // queries)
    kept = np.ones(len(published), bool)
    kept[held_out] = False
    kept = np.flatnonzero(kept)
    vectors = _create_vectors(directory, len(kept), published.shape[1])
    for start in range(0, len(kept), BATCH):
        vectors[start : start + BATCH] = published[kept[start : start + BATCH]]
    vectors.flush()
    is_query = set(held_out.tolist())
    query_texts, texts, start = [], [], 0
    with open(unpacked / "payloads.jsonl", encoding="utf-8") as lines:
        for i, line in enumerate(lines):
            row = json.loads(line)
            if i in is_query:
                query_texts.append(row["title"])
                continue
            texts.append(f"{row['title']}\n{row['text']}")
            if len(texts) == BATCH or start + len(texts) == len(kept):
                _texts(directory, start).write_text(json.dumps(texts))
                start, texts = start + len(texts), []
    query_vectors = np.array(published[held_out])
    shutil.rmtree(unpacked)
    return vectors, query_vectors, query_texts


def _synthetic(rng, directory: Path, rows: int, dim: int, queries: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    centers = rng.normal(0, 1, (_CLUSTERS, _LATENT)).astype("f4")
    up = rng.normal(0, dim**-0.5, (_LATENT, dim)).astype("f4")
    # Word n turns up in proportion to 1 / (n + 10), as in natural language.
    weight = np.cumsum(1 / (np.arange(_WORDS) + 10))

    def make_vectors(count: int) -> np.ndarray:
        latent = centers[rng.integers(_CLUSTERS, size=count)] + rng.normal(0, 0.6, (count, _LATENT)).astype("f4")
        return latent @ up + rng.normal(0, 0.05, (count, dim)).astype("f4")

    def make_texts(count: int, length: int) -> list[str]:
        words = np.searchsorted(weight / weight[-1], rng.random((count, length)))
        return [" ".join(f"w{word}" for word in row) for row in words]

    vectors = _create_vectors(directory, rows, dim)
    for start in range(0, rows, BATCH):
        count = min(BATCH, rows - start)
        vectors[start : start + count] = make_vectors(count)
        _texts(directory, start).write_text(json.dumps(make_texts(count, _WORDS_PER_ROW)))
    vectors.flush()
    return vectors, make_vectors(queries), make_texts(queries, 3)


def load(root: Path, source: str, rows: int, dim: int, queries: int, k: int, seed: int) -> Data:
    """Reads the data set, making it on first use. `rows` and `dim` are for `synthetic` only."""
    recipe = {"version": VERSION, "source": source, "queries": queries, "k": k, "seed": seed}
    if source == "synthetic":
        recipe |= {"rows": rows, "dim": dim}
    directory = root / "-".join(str(value) for key, value in recipe.items() if key != "version")
    marker = directory / "recipe.json"
    if not marker.exists() or json.loads(marker.read_text()) != recipe:
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
        rng = np.random.default_rng(seed)
        if source == "synthetic":
            vectors, query_vectors, query_texts = _synthetic(rng, directory, rows, dim, queries)
        else:
            vectors, query_vectors, query_texts = _wiki(source, directory, queries)
        tags = rng.integers(TAGS, size=len(vectors)).astype("i4")
        query_tags = rng.integers(TAGS, size=queries).astype("i4")
        tagged = _nearest(vectors, query_vectors, k, lambda start, stop: query_tags[:, None] == tags[None, start:stop])
        arrays = {
            "tags": tags,
            "queries": query_vectors,
            "query_tags": query_tags,
            "nearest": _nearest(vectors, query_vectors, k),
            "nearest_tagged": tagged,
        }
        for name, array in arrays.items():
            np.save(directory / f"{name}.npy", array)
        (directory / "query_texts.json").write_text(json.dumps(query_texts))
        marker.write_text(json.dumps(recipe))
    return read(directory)


def read(directory: Path) -> Data:
    arrays = {name: np.load(directory / f"{name}.npy") for name in ("tags", "queries", "query_tags", "nearest", "nearest_tagged")}
    return Data(
        directory=directory,
        vectors=np.load(directory / "vectors.npy", mmap_mode="r"),
        query_texts=json.loads((directory / "query_texts.json").read_text()),
        **arrays,
    )
