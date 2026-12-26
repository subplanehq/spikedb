"""One adapter per engine. Each builds an index on disk, reopens it, and answers three kinds of query
with a list of row ids.

`efforts` are the values of the engine's own recall knob, cheapest first. Every engine stores int8
vectors where it can, because that is what the README's targets are about.
"""

import importlib
import importlib.metadata
import warnings
from datetime import timedelta
from pathlib import Path

import numpy as np

from data import Data


# How many rows of each ranking a hybrid search merges, the same for every engine: deeper lists cost
# more and find rows that are middling in both. ArteryDB merges as many as its `ef`, so at least this.
FUSED = 64


class ArteryDB:
    package = "arterydb"
    module = "arterydb"
    index = "graph, int8"
    kinds = ("vector", "filtered", "hybrid")
    efforts = (16, 32, 64, 128, 256, 512)

    def build(self, path: Path, data: Data) -> None:
        import arterydb
        import pyarrow as pa

        vector = pa.field(
            "vector", pa.list_(pa.float32(), data.dim), metadata={"artery.encoding": "i8", "artery.metric": "cosine"}
        )
        schema = pa.schema([("id", pa.int64()), vector, ("tag", pa.string()), ("text", pa.string())])
        # A bulk load is one build, not a background build after each batch.
        table = arterydb.connect(path, auto_optimize=False).create_table("bench", schema=schema)
        for rows in _arrow_batches(data):
            table.add(rows)
        self._index(table)

    def _index(self, table) -> None:
        # Disk is measured once the table has its final indexes, without the history of the build.
        table.optimize(cleanup_older_than=timedelta(0))

    def open(self, path: Path) -> None:
        import arterydb

        self.table = arterydb.connect(path).open_table("bench")

    def search(self, k, effort, vector, where=None, text=None) -> list[int]:
        if text is None:
            query = self.table.search(vector)
        else:
            query = self.table.search(query_type="hybrid").vector(vector).text(text)
            effort = max(effort, FUSED)
        if where is not None:
            query = query.where(f"tag = '{where}'")
        return query.ef(effort).select(["id"]).limit(k).to_arrow().column("id").to_pylist()


class ArteryDBFilter(ArteryDB):
    """ArteryDB told which column searches filter on, as Qdrant Edge is by its payload index."""

    index = "graph with filter links, int8"

    def _index(self, table) -> None:
        table.create_index(filter_column="tag")
        table.cleanup_old_versions(timedelta(0))


class LanceDB:
    """LanceDB's default index, IVF-PQ with its re-ranking step, plus scalar and text indexes."""

    package = "lancedb"
    module = "lancedb"
    index = "IVF-PQ, re-ranked"
    kinds = ("vector", "filtered", "hybrid")
    efforts = ((5, 5), (10, 10), (20, 10), (50, 20), (100, 50))

    def _create_vector_index(self, table, data: Data) -> None:
        table.create_index(
            metric="cosine",
            num_partitions=max(1, int(data.rows**0.5)),
            num_sub_vectors=data.dim // 8,
            vector_column_name="vector",
            index_type="IVF_PQ",
        )

    def build(self, path: Path, data: Data) -> None:
        import lancedb

        table = None
        for rows in _arrow_batches(data):
            if table is None:
                table = lancedb.connect(path).create_table("bench", data=rows)
            else:
                table.add(rows)
        self._create_vector_index(table, data)
        table.create_scalar_index("tag", index_type="BITMAP")
        table.create_fts_index("text", stem=False, remove_stop_words=False)
        with warnings.catch_warnings():
            # Nobody else has this build directory open, so keep only the final version.
            warnings.filterwarnings("ignore", message="optimize\\(cleanup_older_than=0\\)", category=UserWarning)
            table.optimize(cleanup_older_than=timedelta(0))

    def open(self, path: Path) -> None:
        import lancedb

        self.table = lancedb.connect(path).open_table("bench")

    def _tune(self, query, effort, k, limit):
        nprobes, refine = effort
        # It scores `refine` times `limit` candidates again. Keep that many the same when `limit` grows.
        return query.nprobes(nprobes).refine_factor(-(-refine * k // limit))

    def search(self, k, effort, vector, where=None, text=None) -> list[int]:
        if text is None:
            query = self.table.search(vector)
        else:
            query = self.table.search(query_type="hybrid").vector(vector).text(text)
        if where is not None:
            query = query.where(f"tag = '{where}'")
        # LanceDB merges as many rows of each ranking as it is asked to return.
        limit = k if text is None else FUSED
        return self._tune(query, effort, k, limit).select(["id"]).limit(limit).to_arrow().column("id").to_pylist()[:k]


class LanceDBHnsw(LanceDB):
    """LanceDB's closest match to ArteryDB's own index."""

    index = "IVF-HNSW-SQ, int8"
    efforts = ((1, 32), (1, 64), (2, 128), (4, 256), (8, 512))

    def _create_vector_index(self, table, data: Data) -> None:
        table.create_index(
            metric="cosine",
            num_partitions=max(1, data.rows // 1_000_000),
            vector_column_name="vector",
            index_type="IVF_HNSW_SQ",
        )

    def _tune(self, query, effort, k, limit):
        nprobes, ef = effort
        return query.nprobes(nprobes).ef(max(ef, limit))


class USearch:
    """An index library: vectors and ids only, so it takes no part in filtered or hybrid search."""

    package = "usearch"
    module = "usearch.index"
    index = "HNSW, int8"
    kinds = ("vector",)
    efforts = (16, 32, 64, 128, 256, 512)

    def build(self, path: Path, data: Data) -> None:
        from usearch.index import Index

        index = Index(ndim=data.dim, metric="cos", dtype="i8")
        for start, vectors, _, _ in data.batches():
            index.add(np.arange(start, start + len(vectors)), vectors)
        path.mkdir(parents=True, exist_ok=True)
        index.save(str(path / "bench.usearch"))

    def open(self, path: Path) -> None:
        from usearch.index import Index

        self.table = Index.restore(str(path / "bench.usearch"), view=True)

    def search(self, k, effort, vector, where=None, text=None) -> list[int]:
        self.table.expansion_search = effort
        return self.table.search(vector, k).keys.tolist()


class QdrantEdge:
    package = "qdrant-edge-py"
    module = "qdrant_edge"
    index = "HNSW, int8, re-scored if needed"
    kinds = ("vector", "filtered", "hybrid")
    # (ef, how many times `k` candidates to score again with the original vectors, or 0). Its int8
    # scores alone stop short of 95% recall on some data, whatever the ef.
    efforts = ((16, 0), (64, 0), (16, 2), (32, 2), (64, 2), (64, 4), (128, 4), (256, 4))

    def build(self, path: Path, data: Data) -> None:
        import qdrant_edge as q

        path.mkdir(parents=True, exist_ok=True)
        config = q.EdgeConfig(
            vectors={"dense": q.EdgeVectorParams(size=data.dim, distance=q.Distance.Cosine)},
            sparse_vectors={"text": q.EdgeSparseVectorParams(modifier=q.Modifier.Idf)},
            quantization_config=q.ScalarQuantizationConfig(type=q.ScalarType.Int8, always_ram=True),
        )
        shard = q.EdgeShard.create(str(path), config)
        shard.update(q.UpdateOperation.create_field_index("tag", q.PayloadSchemaType.Keyword))
        bm25 = self._bm25(q)
        for start, vectors, tags, texts in data.batches():
            points = [
                q.Point(
                    id=start + i,
                    vector={"dense": vectors[i].tolist(), "text": bm25.embed_document(texts[i])},
                    payload={"tag": tags[i], "text": texts[i]},
                )
                for i in range(len(tags))
            ]
            shard.update(q.UpdateOperation.upsert_points(points))
        shard.optimize()
        shard.flush()
        shard.close()

    @staticmethod
    def _bm25(q):
        return q.Bm25(q.Bm25Config(avg_len=30.0, stopwords=q.StopwordsSet(), stemmer=q.DisabledStemmer()))

    def open(self, path: Path) -> None:
        import qdrant_edge as q

        self.q = q
        self.bm25 = self._bm25(q)
        self.table = q.EdgeShard.load(str(path))

    def search(self, k, effort, vector, where=None, text=None) -> list[int]:
        q = self.q
        keep = None
        if where is not None:
            keep = q.Filter(must=[q.FieldCondition(key="tag", match=q.MatchValue(where))])
        dense = q.Query.Nearest(vector.tolist(), using="dense")
        ef, rescore = effort
        quantization = q.QuantizationSearchParams(rescore=rescore > 0, oversampling=float(rescore) or None)
        params = q.SearchParams(hnsw_ef=ef, quantization=quantization)
        if text is None:
            request = q.QueryRequest(query=dense, limit=k, filter=keep, params=params)
        else:
            words = q.Query.Nearest(self.bm25.embed_query(text), using="text")
            parts = [
                q.Prefetch(query=dense, limit=FUSED, filter=keep, params=params),
                q.Prefetch(query=words, limit=FUSED, filter=keep),
            ]
            request = q.QueryRequest(query=q.Fusion.Rrf(k=60), prefetches=parts, limit=k)
        return [point.id for point in self.table.query(request)]


ENGINES = {
    "arterydb": ArteryDB,
    "arterydb-filter": ArteryDBFilter,
    "lancedb": LanceDB,
    "lancedb-hnsw": LanceDBHnsw,
    "usearch": USearch,
    "qdrant-edge": QdrantEdge,
}


def version(engine) -> str:
    try:
        return importlib.metadata.version(engine.package)
    except importlib.metadata.PackageNotFoundError:
        return importlib.import_module(engine.module).__version__


def _arrow_batches(data: Data):
    import pyarrow as pa

    for start, vectors, tags, texts in data.batches():
        column = pa.FixedSizeListArray.from_arrays(pa.array(vectors.reshape(-1)), data.dim)
        yield pa.table({"id": pa.array(range(start, start + len(tags))), "vector": column, "tag": tags, "text": texts})
