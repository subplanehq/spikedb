"""How search rankings are merged or reranked.

`RRFReranker` and `LinearCombinationReranker` (with `fill=1.0`) run inside the library for hybrid
queries; custom `Reranker` subclasses and standalone `rerank_hybrid` calls run in Python.
"""

from abc import ABC, abstractmethod
from typing import Any

import pyarrow as pa

__all__ = ["LinearCombinationReranker", "RRFReranker", "Reranker"]


def _with_nullable_float(schema: pa.Schema, name: str) -> pa.Schema:
    index = schema.get_field_index(name)
    field = pa.field(name, pa.float32(), nullable=True)
    return schema.append(field) if index == -1 else schema.set(index, field)


def _set_relevance_score(table: pa.Table, values: list[float]) -> pa.Table:
    column = pa.array(values, type=pa.float32())
    if "_relevance_score" in table.column_names:
        return table.set_column(table.column_names.index("_relevance_score"), "_relevance_score", column)
    return table.append_column("_relevance_score", column)


class Reranker(ABC):
    """Base interface for hybrid, vector, and full-text rerankers."""

    def __init__(self, return_score: str = "relevance"):
        if return_score not in ("relevance", "all"):
            raise ValueError("score must be either 'relevance' or 'all'")
        self.score = return_score

    def __str__(self) -> str:
        return type(self).__name__

    def rerank_vector(self, query: str, vector_results: pa.Table) -> pa.Table:
        """Reranks vector search results. Subclasses override this to support vector reranking."""
        raise NotImplementedError(f"{type(self).__name__} does not implement rerank_vector")

    def rerank_fts(self, query: str, fts_results: pa.Table) -> pa.Table:
        """Reranks full-text search results. Subclasses override this to support FTS reranking."""
        raise NotImplementedError(f"{type(self).__name__} does not implement rerank_fts")

    @abstractmethod
    def rerank_hybrid(self, query: str, vector_results: pa.Table, fts_results: pa.Table) -> pa.Table:
        """Merges and reranks vector and full-text search results."""

    def merge_results(self, vector_results: pa.Table, fts_results: pa.Table) -> pa.Table:
        """Deduplicates on `_rowid`, preserving column types and keeping nullable `_distance` and `_score`."""
        for table in (vector_results, fts_results):
            if table.num_rows > 0 and "_rowid" not in table.column_names:
                raise ValueError(
                    "'_rowid' is required for deduplication. "
                    "add _rowid to search results like this: `search().with_row_id(True)`"
                )
        schema = pa.unify_schemas([vector_results.schema, fts_results.schema])
        schema = _with_nullable_float(schema, "_distance")
        schema = _with_nullable_float(schema, "_score")
        if vector_results.num_rows == 0 and fts_results.num_rows == 0:
            return schema.empty_table()
        rows: dict[Any, dict[str, Any]] = {}
        if vector_results.num_rows > 0:
            for row in vector_results.to_pylist():
                row_id = row["_rowid"]
                if row_id not in rows:
                    rows[row_id] = row
        if fts_results.num_rows > 0:
            for row in fts_results.to_pylist():
                row_id = row["_rowid"]
                if row_id in rows:
                    if "_score" in row and rows[row_id].get("_score") is None:
                        rows[row_id]["_score"] = row["_score"]
                else:
                    rows[row_id] = row
        return pa.Table.from_pylist(list(rows.values()), schema=schema)

    def _keep_relevance_score(self, results: pa.Table) -> pa.Table:
        if self.score == "relevance":
            drop = [name for name in ("_score", "_distance") if name in results.column_names]
            if drop:
                results = results.drop_columns(drop)
        return results


class RRFReranker(Reranker):
    """Reciprocal rank fusion: each ranking adds `1 / (K + rank)`."""

    def __init__(self, K: int = 60, return_score: str = "relevance"):
        if K <= 0:
            raise ValueError("K must be greater than 0")
        super().__init__(return_score)
        self.K = K

    @property
    def return_score(self) -> str:
        return self.score

    def __repr__(self) -> str:
        return f"RRFReranker(K={self.K}, return_score={self.score!r})"

    def __str__(self) -> str:
        return f"RRFReranker(K={self.K})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, RRFReranker) and self.K == other.K and self.score == other.score

    def _fusion(self) -> dict:
        return {"rrf": {"k": self.K}}

    def rerank_hybrid(self, query: str, vector_results: pa.Table, fts_results: pa.Table) -> pa.Table:
        combined = self.merge_results(vector_results, fts_results)
        scores: dict[Any, float] = {}
        for table in (vector_results, fts_results):
            if table.num_rows > 0:
                for rank, row_id in enumerate(table["_rowid"].to_pylist(), 1):
                    scores[row_id] = scores.get(row_id, 0.0) + 1.0 / (rank + self.K)
        combined = _set_relevance_score(combined, [scores[row_id] for row_id in combined["_rowid"].to_pylist()])
        combined = combined.sort_by([("_relevance_score", "descending")])
        return self._keep_relevance_score(combined)


class LinearCombinationReranker(Reranker):
    """`weight * (1 - distance) + (1 - weight) * score`, filling missing scores from `fill`."""

    def __init__(self, weight: float = 0.7, fill: float = 1.0, return_score: str = "relevance"):
        if not 0 <= weight <= 1:
            raise ValueError("weight must be between 0 and 1.")
        super().__init__(return_score)
        self.weight = weight
        self.fill = fill

    @property
    def return_score(self) -> str:
        return self.score

    def __repr__(self) -> str:
        return f"LinearCombinationReranker(weight={self.weight}, fill={self.fill}, return_score={self.score!r})"

    def __str__(self) -> str:
        return f"LinearCombinationReranker(weight={self.weight}, fill={self.fill})"

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, LinearCombinationReranker)
            and self.weight == other.weight
            and self.fill == other.fill
            and self.score == other.score
        )

    def _fusion(self) -> dict:
        return {"linear": {"weight": self.weight}}

    def rerank_hybrid(self, query: str, vector_results: pa.Table, fts_results: pa.Table) -> pa.Table:
        if vector_results.num_rows == 0 and fts_results.num_rows == 0:
            results = _set_relevance_score(self.merge_results(vector_results, fts_results), [])
            return self._keep_relevance_score(results)
        if vector_results.num_rows == 0:
            scores = [(1.0 - self.fill) if s is None else s for s in fts_results["_score"].to_pylist()]
            results = _set_relevance_score(fts_results, scores)
            if self.score == "all" and "_distance" not in results.column_names:
                results = results.append_column("_distance", pa.nulls(results.num_rows, type=pa.float32()))
            return self._keep_relevance_score(results)
        if fts_results.num_rows == 0:
            scores = [1.0 - (self.fill if d is None else d) for d in vector_results["_distance"].to_pylist()]
            results = _set_relevance_score(vector_results, scores)
            if self.score == "all" and "_score" not in results.column_names:
                results = results.append_column("_score", pa.nulls(results.num_rows, type=pa.float32()))
            return self._keep_relevance_score(results)

        combined = self.merge_results(vector_results, fts_results)
        distances = combined["_distance"].to_pylist()
        text_scores = combined["_score"].to_pylist()
        relevance = [
            self.weight * (1.0 - (self.fill if dist is None else dist))
            + (1.0 - self.weight) * ((1.0 - self.fill) if score is None else score)
            for dist, score in zip(distances, text_scores)
        ]
        combined = _set_relevance_score(combined, relevance)
        combined = combined.sort_by([("_relevance_score", "descending")])
        return self._keep_relevance_score(combined)
