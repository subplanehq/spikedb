"""The chained search builder: `table.search(v).where("tag = 'a'").limit(10).to_list()`."""

import json
import re
from array import array
from bisect import bisect_left
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pyarrow as pa

from . import _arrow
from .exceptions import FilterError
from .fulltext import (
    BooleanQuery,
    BoostQuery,
    CombinedFieldsQuery,
    FullTextOperator,
    FullTextQuery,
    MatchQuery,
    MultiMatchQuery,
    Occur,
    PhraseQuery,
    engine_text,
)
from .rerankers import LinearCombinationReranker, RRFReranker, _set_relevance_score, _with_nullable_float

if TYPE_CHECKING:
    from .table import Table

__all__ = [
    "BooleanQuery",
    "BoostQuery",
    "ColumnOrdering",
    "CombinedFieldsQuery",
    "FullTextOperator",
    "FullTextQuery",
    "MatchQuery",
    "MultiMatchQuery",
    "Occur",
    "PhraseQuery",
    "QueryBuilder",
]

_DEFAULT_LIMIT = 10
_MAX_LIMIT = 2**32 - 1
METRICS = ("l2", "cosine", "dot", "hamming")
_QUERY_TYPES = ("auto", "vector", "fts", "hybrid")
_ROW_ID = "_rowid"
_COMPUTED = (_ROW_ID, "_distance", "_score", "_relevance_score")


_QUOTED = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|`[^`]*`")


def _all_of(filters: list[str]) -> str:
    if len(filters) == 1:
        return filters[0]
    for text in filters:
        # A stray parenthesis would close the one added here, and let this filter undo the others.
        depth = 0
        for character in _QUOTED.sub("", text):
            depth += (character == "(") - (character == ")")
            if depth < 0:
                break
        if depth != 0:
            raise FilterError(f"unbalanced parentheses in {text!r}")
    return " AND ".join(f"({text})" for text in filters)


def _normalize_scores(scores: pa.Array, tie_value: float = 0.0) -> pa.Array:
    import pyarrow.compute as pc

    if len(scores) == 0:
        return scores
    bounds = pc.min_max(scores).as_py()
    low, high = bounds["min"], bounds["max"]
    if low is None or high is None:
        return scores
    low_s = pa.scalar(low, scores.type)
    high_s = pa.scalar(high, scores.type)
    rng = pc.subtract(high_s, low_s)
    if not pc.equal(rng, pa.scalar(0.0, scores.type)).as_py():
        return pc.divide(pc.subtract(scores, low_s), rng)
    return pc.add(pc.subtract(scores, low_s), pa.scalar(tie_value, scores.type))


def _check_reranker_result(result: Any, method: str) -> pa.Table:
    if not isinstance(result, pa.Table):
        raise TypeError(f"{method} must return a pyarrow.Table, got {type(result)}")
    if "_relevance_score" not in result.column_names:
        raise ValueError(f"{method} must return a pyarrow.Table with a column named `_relevance_score`")
    return result


def _restore_score(
    results: pa.Table, name: str, original_values: pa.Array | None, original_row_ids: pa.Array | None
) -> pa.Table:
    import pyarrow.compute as pc

    if name not in results.column_names or original_values is None or _ROW_ID not in results.column_names:
        return results
    indices = pc.index_in(results[_ROW_ID], original_row_ids, skip_nulls=True)
    restored = pc.take(original_values, indices)
    idx = results.column_names.index(name)
    return results.set_column(idx, pa.field(name, restored.type, nullable=True), restored)


@dataclass(frozen=True)
class ColumnOrdering:
    """A single sort key for `order_by`, matching `lancedb.query.ColumnOrdering`."""

    column_name: str
    ascending: bool = True
    nulls_first: bool = False


_COLUMN_ORDERING_KEYS = frozenset({"column_name", "ascending", "nulls_first"})
_ORDERING_EXAMPLE = '[{"column_name": "id", "ascending": True}]'


def _normalize_ordering_item(item: Any, index: int) -> ColumnOrdering:
    prefix = f"order_by entry {index}"
    if isinstance(item, ColumnOrdering):
        if not item.column_name:
            raise ValueError(f"{prefix} has an empty column_name")
        return item
    if isinstance(item, str):
        if not item:
            raise ValueError(f"{prefix} is an empty column name")
        return ColumnOrdering(column_name=item)
    if isinstance(item, tuple):
        if len(item) != 2:
            raise ValueError(f"{prefix} must be a (column_name, 'asc'|'desc') tuple; got {item!r}")
        column_name, direction = item
        if not isinstance(column_name, str) or not column_name:
            raise ValueError(f"{prefix} must start with a non-empty column name; got {item!r}")
        if not isinstance(direction, str) or direction.lower() not in ("asc", "desc"):
            raise ValueError(f"{prefix} has invalid direction {direction!r}; expected 'asc' or 'desc'")
        return ColumnOrdering(column_name=column_name, ascending=direction.lower() == "asc")
    if isinstance(item, dict):
        unknown_keys = set(item) - _COLUMN_ORDERING_KEYS
        if unknown_keys:
            raise ValueError(
                f"{prefix} has unsupported key(s) {sorted(map(str, unknown_keys))}; "
                f"expected keys: {sorted(_COLUMN_ORDERING_KEYS)}. Example: {_ORDERING_EXAMPLE}"
            )
        if "column_name" not in item:
            raise ValueError(f"{prefix} is missing 'column_name'. Example: {_ORDERING_EXAMPLE}")
        column_name = item["column_name"]
        if not isinstance(column_name, str) or not column_name:
            raise ValueError(f"{prefix} has an invalid or empty column_name")
        ascending = item.get("ascending", True)
        nulls_first = item.get("nulls_first", False)
        if not isinstance(ascending, bool) or not isinstance(nulls_first, bool):
            raise ValueError(f"{prefix} 'ascending' and 'nulls_first' must be bools")
        return ColumnOrdering(column_name=column_name, ascending=ascending, nulls_first=nulls_first)
    raise TypeError(
        f"{prefix} must be a column name, a (column_name, 'asc'|'desc') tuple, "
        f"a ColumnOrdering, or a dict with 'column_name'; got {type(item).__name__}"
    )


def _normalize_ordering(ordering: Any) -> list[ColumnOrdering] | None:
    if ordering is None:
        return None
    if isinstance(ordering, tuple):
        items: list[Any] = [ordering]
    elif isinstance(ordering, list):
        items = ordering
    else:
        items = [ordering]
    normalized = [_normalize_ordering_item(item, index) for index, item in enumerate(items)]
    return normalized or None


def _embedding_for(table: "Table", vector_column: str | None) -> tuple[str, Any] | None:
    funcs = table.embedding_functions
    if not funcs:
        return None
    if vector_column is not None:
        conf = funcs.get(vector_column)
        return (vector_column, conf) if conf is not None else None
    if len(funcs) == 1:
        return next(iter(funcs.items()))
    vector_cols = [f.name for f in table.schema if _arrow.is_vector(f.type)]
    if len(vector_cols) == 1 and vector_cols[0] in funcs:
        return vector_cols[0], funcs[vector_cols[0]]
    if len(vector_cols) > 1:
        raise ValueError(f"Table has multiple vector columns {vector_cols}; specify vector_column_name")
    return None


def _embed_query(conf: Any, query: str) -> array:
    embedded = conf.function.compute_query_embeddings(query)
    if not embedded or embedded[0] is None:
        raise ValueError("embedding function returned no vector for query")
    return _arrow.query_vector(embedded[0])


class QueryBuilder:
    """Each method returns the builder; `to_arrow`, `to_list`, `to_pandas` and `to_polars` run it."""

    def __init__(
        self,
        table: "Table",
        query: Any,
        vector_column: str | None,
        query_type: str,
        fts_columns: str | list[str] | None,
        operator: str | None = None,
    ):
        if query_type not in _QUERY_TYPES:
            raise ValueError(f"query_type must be one of {', '.join(_QUERY_TYPES)}, not {query_type!r}")
        self._table = table
        self._type = query_type
        self._options: dict[str, Any] = {}
        self._vector: array | None = None
        self._vectors: list[array] = []
        self._range: tuple[float | None, float | None] = (None, None)
        self._limit: int | None = _DEFAULT_LIMIT
        self._offset = 0
        self._filters: list[str] = []
        self._order_by: list[ColumnOrdering] | None = None
        self._select: list[str] | None = None
        self._compute: dict[str, str] = {}
        self._row_id = False
        self._text: str | FullTextQuery | None = None
        self._text_columns = [fts_columns] if isinstance(fts_columns, str) else list(fts_columns or [])
        self._operator: FullTextOperator | None = None
        self._phrase = False
        self._reranker: Any = None
        self._reranker_query: str | None = None
        if vector_column is not None:
            self._options["vector_column"] = vector_column
        if len(self._text_columns) == 1:
            self._options["text_column"] = self._text_columns[0]
        if operator is not None and (not isinstance(query, str) or query_type not in ("auto", "fts")):
            raise ValueError("operator requires a string full-text query")
        if query is None:
            if query_type == "auto":
                self._limit = None
        elif isinstance(query, FullTextQuery):
            if query_type == "vector":
                col = vector_column or "vector"
                raise ValueError(f"Column '{col}' has no registered embedding function.")
            self._text = query
        elif isinstance(query, str):
            if query_type == "fts":
                self._text = query
            elif query_type == "vector":
                found = _embedding_for(table, vector_column)
                if found is None:
                    col = vector_column or "vector"
                    raise ValueError(f"Column '{col}' has no registered embedding function.")
                col, conf = found
                self._options["vector_column"] = col
                self._vector = _embed_query(conf, query)
            elif query_type == "hybrid":
                found = _embedding_for(table, vector_column)
                if found is None:
                    col = vector_column or "vector"
                    raise ValueError(
                        f"Column '{col}' has no registered embedding function; hybrid search needs a vector."
                    )
                col, conf = found
                self._options["vector_column"] = col
                self._vector = _embed_query(conf, query)
                self._text = query
            else:  # auto
                found = _embedding_for(table, vector_column)
                if found is not None:
                    if operator is not None:
                        raise ValueError("operator requires a string full-text query")
                    col, conf = found
                    self._options["vector_column"] = col
                    self._vector = _embed_query(conf, query)
                    self._type = "vector"
                else:
                    self._text = query
        elif query_type == "fts":
            raise TypeError(f"'fts' query must be a string or a FullTextQuery: {type(query)}")
        elif _arrow.several_vectors(query):
            if query_type == "hybrid":
                raise NotImplementedError("a hybrid search takes one vector")
            self._vectors = [_arrow.query_vector(vector) for vector in query]
            self._vector = self._vectors[0]
        else:
            self._vector = _arrow.query_vector(query)
        if operator is not None:
            self.operator(operator)

    def vector(self, vector: Any) -> "QueryBuilder":
        """The vector half of a hybrid search."""
        self._require_hybrid("vector")
        self._vector = _arrow.query_vector(vector)
        return self

    def text(self, text: str | FullTextQuery) -> "QueryBuilder":
        """The text half of a hybrid search."""
        self._require_hybrid("text")
        self._text = text
        return self

    def operator(self, operator: FullTextOperator | str | None) -> "QueryBuilder":
        """`"AND"` finds rows with all words of a string, and `"OR"`, the default, those with any."""
        if operator is not None and not isinstance(self._text, str):
            raise ValueError("operator requires a string full-text query")
        self._operator = None if operator is None else FullTextOperator(operator)
        return self

    def phrase_query(self, phrase_query: bool = True) -> "QueryBuilder":
        """Takes a string for a phrase, as if it were in double quotes. The column has to be indexed with
        `with_position=True`."""
        self._phrase = phrase_query
        return self

    def _require_hybrid(self, method: str) -> None:
        if self._type != "hybrid":
            raise ValueError(f'{method}() needs search(query_type="hybrid")')

    def where(self, where: str, prefilter: bool | None = None) -> "QueryBuilder":
        """Keeps rows matching a SQL condition. Repeated calls must all match.

        `prefilter=True` (the default) filters before ranking; `prefilter=False` filters after
        ranking; `prefilter=None` keeps the query's current setting.
        """
        self._filters.append(where)
        if prefilter is False:
            self._options["postfilter"] = True
        elif prefilter is True:
            self._options.pop("postfilter", None)
        return self

    def limit(self, limit: int | None) -> "QueryBuilder":
        """How many rows to return: 10 by default for a search, all of them without a query."""
        if limit is None or limit <= 0:
            if self._vector is not None:
                raise ValueError("Limit is required for ANN/KNN queries")
            limit = None
        self._limit = limit
        return self

    def offset(self, offset: int) -> "QueryBuilder":
        self._offset = max(offset or 0, 0)
        return self

    def order_by(self, ordering: Any = None) -> "QueryBuilder":
        """Set the ordering for the results.

        Accepts a column name, `(column_name, 'asc'|'desc')`, `ColumnOrdering`, a dict with
        `column_name` (and optional `ascending`/`nulls_first`), a list of those, or `None`/`[]` to clear.
        """
        self._order_by = _normalize_ordering(ordering)
        return self

    def select(self, columns: list[str] | dict[str, str]) -> "QueryBuilder":
        """The columns to return, or SQL expressions by name: `{"days": "hours / 24", "closeness": "1 - _distance"}`.
        Scores always come along."""
        if isinstance(columns, dict):
            for source in columns.values():
                if not isinstance(source, str):
                    raise TypeError(f"an expression must be a string, not {source!r}")
            # A result has these anyway.
            self._compute = {name: source for name, source in columns.items() if name != source or name not in _COMPUTED}
            if taken := self._compute.keys() & set(_COMPUTED):
                raise ValueError(f"select cannot name a column {min(taken)}")
            columns = [name for name in columns if name in _COMPUTED]
        elif isinstance(columns, list):
            self._compute = {}
        else:
            raise ValueError("columns must be a list of names or a dictionary of names and expressions")
        self._row_id = self._row_id or _ROW_ID in columns
        self._select = [name for name in columns if name not in _COMPUTED]
        return self

    def with_row_id(self, with_row_id: bool = True) -> "QueryBuilder":
        self._row_id = with_row_id
        return self

    def metric(self, metric: str) -> "QueryBuilder":
        if metric.lower() not in METRICS:
            raise ValueError(f"metric must be one of {', '.join(METRICS)}, not {metric!r}")
        self._options["metric"] = metric.lower()
        return self

    distance_type = metric

    def distance_range(self, lower_bound: float | None = None, upper_bound: float | None = None) -> "QueryBuilder":
        """Keeps rows with `lower_bound <= _distance < upper_bound`."""
        if self._vector is None or self._type == "hybrid":
            raise ValueError("distance_range needs a vector search")
        self._range = (lower_bound, upper_bound)
        return self

    def ef(self, ef: int) -> "QueryBuilder":
        """How many candidates graph search keeps. Higher finds more true neighbors, more slowly."""
        if ef <= 0:
            raise ValueError("ef must be positive")
        self._options["ef"] = ef
        return self

    def nprobes(self, nprobes: int) -> "QueryBuilder":
        """Does nothing: it tunes LanceDB's IVF index, which ArteryDB does not have. See `ef`."""
        return self

    def refine_factor(self, refine_factor: int) -> "QueryBuilder":
        """Does nothing: it tunes LanceDB's PQ index, which ArteryDB does not have. See `ef`."""
        return self

    def fast_search(self) -> "QueryBuilder":
        """Does nothing: kept for LanceDB compatibility."""
        return self

    def bypass_vector_index(self) -> "QueryBuilder":
        """Does nothing: kept for LanceDB compatibility."""
        return self

    def rerank(self, reranker: Any = None, *, query_string: str | None = None) -> "QueryBuilder":
        """How a hybrid, vector, or full-text search merges or reranks its results."""
        if self._type == "auto" and self._vector is None and self._text is None:
            raise ValueError("rerank() needs a hybrid, vector, or full-text search")
        if reranker is None:
            reranker = RRFReranker()
        if not any(
            callable(getattr(reranker, name, None)) for name in ("rerank_hybrid", "rerank_vector", "rerank_fts")
        ):
            raise TypeError("reranker must implement rerank_hybrid, rerank_vector, or rerank_fts")
        is_vector = self._type == "vector" or (self._type == "auto" and self._vector is not None)
        if is_vector:
            if query_string is None:
                raise ValueError(
                    "The query used for vector search is not a string. "
                    "In this case, the reranker query needs to be specified explicitly."
                )
            if not isinstance(query_string, str):
                raise ValueError("Reranking currently only supports string queries")
        elif query_string is not None and not isinstance(query_string, str):
            raise ValueError("Reranking currently only supports string queries")
        self._reranker_query = query_string
        if self._type == "hybrid" and (
            type(reranker) is RRFReranker
            or (type(reranker) is LinearCombinationReranker and reranker.fill == 1.0)
        ):
            self._reranker = None
            self._options["fusion"] = reranker._fusion()
            if reranker.score == "all":
                self._options["return_score"] = "all"
                self._row_id = True
            else:
                self._options.pop("return_score", None)
            return self
        self._options.pop("return_score", None)
        self._reranker = reranker
        if getattr(reranker, "score", None) == "all":
            self._row_id = True
        return self

    def _query(self) -> dict[str, Any]:
        if self._type == "hybrid":
            if self._vector is None:
                raise ValueError(
                    "a hybrid search needs a vector: use "
                    'search(query_type="hybrid").vector(v).text("words") or register an embedding function'
                )
            if self._text is None:
                raise ValueError('a hybrid search needs text: add .text("words")')
        elif self._type != "auto" and self._vector is None and self._text is None:
            raise ValueError(f"a {self._type!r} search needs a query")
        query = dict(self._options)
        if self._text is not None:
            query["text"] = engine_text(self._text, self._text_columns, self._operator, self._phrase)
        if self._filters:
            query["filter"] = _all_of(self._filters)
        if self._order_by is not None:
            query["order_by"] = [
                {"column": o.column_name, "ascending": o.ascending, "nulls_first": o.nulls_first}
                for o in self._order_by
            ]
        query["limit"] = _MAX_LIMIT if self._limit is None else min(self._limit + self._offset, _MAX_LIMIT)
        if self._select is not None:
            query["select"] = self._select
        if self._compute:
            query["compute"] = self._compute
        return query

    def to_arrow(self) -> pa.Table:
        query = self._query()
        if not self._vectors:
            return self._run_reranked(query, self._vector) if self._reranker is not None else self._run(query, self._vector)
        dim = len(self._vectors[0])
        if (
            self._reranker is None
            and self._range == (None, None)
            and not self._offset
            and dim
            and all(len(v) == dim for v in self._vectors)
        ):
            rows = self._table._search_many(json.dumps(query).encode(), self._vectors)
            names = [name for name in rows.column_names if name != _ROW_ID]
            rows = rows.select([*names, _ROW_ID] if self._row_id else names)
            found = [len(chunk) for chunk in rows.column(0).chunks]
        else:
            runner = self._run_reranked if self._reranker is not None else self._run
            tables = [runner(query, vector) for vector in self._vectors]
            rows, found = pa.concat_tables(tables), [len(table) for table in tables]
        numbers = array("i")
        for i, count in enumerate(found):
            numbers.extend([i] * count)
        index = pa.Array.from_buffers(pa.int32(), len(numbers), [None, pa.py_buffer(numbers)])
        return rows.add_column(0, "query_index", index)

    def _run(self, query: dict[str, Any], vector: array | None) -> pa.Table:
        if self._range == (None, None):
            rows = self._table._search(json.dumps(query).encode(), vector, self._row_id)
        else:
            rows = self._in_range(query, vector)
        return rows.slice(self._offset, self._limit) if self._offset else rows

    def _query_text(self) -> str:
        if self._reranker_query is not None:
            return self._reranker_query
        if isinstance(self._text, str):
            return self._text
        return "" if self._text is None else str(self._text)

    def _postfilter_table(self, results: pa.Table) -> pa.Table:
        import pyarrow.compute as pc

        if results.num_rows == 0 or not self._filters:
            return results
        if _ROW_ID not in results.column_names:
            raise ValueError("postfilter with a custom reranker requires '_rowid' in the reranker output")
        filter_query = json.dumps({"filter": _all_of(self._filters), "limit": _MAX_LIMIT, "select": []}).encode()
        allowed = self._table._search(filter_query, None, True)
        if allowed.num_rows == 0:
            return results.slice(0, 0)
        return results.filter(pc.is_in(results[_ROW_ID], value_set=allowed[_ROW_ID]))

    def _project_reranked(self, results: pa.Table) -> pa.Table:
        if not self._row_id and _ROW_ID in results.column_names:
            results = results.drop_columns([_ROW_ID])
        if self._select is None:
            return results
        wanted = list(self._select)
        for name in _COMPUTED:
            if name in results.column_names and name not in wanted:
                wanted.append(name)
        return results.select(wanted)

    def _run_reranked(self, query: dict[str, Any], vector: array | None) -> pa.Table:
        wanted = query["limit"]
        drop_keys = {"select", "compute", "fusion", "return_score"}
        if self._type == "hybrid":
            if not callable(getattr(self._reranker, "rerank_hybrid", None)):
                raise TypeError(f"{type(self._reranker).__name__} does not implement rerank_hybrid")
            postfilter = bool(query.get("postfilter") and self._filters)
            leg_limit = max(wanted, query["ef"]) if "ef" in query else wanted
            skip = drop_keys | {"postfilter"} | ({"filter"} if postfilter else set())
            vec_query = {k: v for k, v in query.items() if k not in skip and k != "text"}
            fts_query = {
                k: v for k, v in query.items() if k not in skip and k not in ("vector_column", "metric", "ef")
            }
            vec_query["limit"] = leg_limit
            fts_query["limit"] = leg_limit
            vec_table = self._table._search(json.dumps(vec_query).encode(), vector, True)
            fts_table = self._table._search(json.dumps(fts_query).encode(), None, True)
            if vec_table.num_rows == 0 and fts_table.num_rows == 0:
                schema = pa.unify_schemas([vec_table.schema, fts_table.schema])
                schema = _with_nullable_float(schema, "_distance")
                schema = _with_nullable_float(schema, "_score")
                empty = _set_relevance_score(schema.empty_table(), [])
                if getattr(self._reranker, "score", "relevance") == "relevance":
                    drop = [name for name in ("_score", "_distance") if name in empty.column_names]
                    if drop:
                        empty = empty.drop_columns(drop)
                return self._project_reranked(empty)
            orig_distances = orig_scores = orig_vec_rowids = orig_fts_rowids = None
            if vec_table.num_rows > 0:
                dist_i = vec_table.column_names.index("_distance")
                orig_distances = vec_table.column(dist_i)
                orig_vec_rowids = vec_table.column(_ROW_ID)
                vec_table = vec_table.set_column(
                    dist_i, vec_table.field(dist_i), _normalize_scores(orig_distances, tie_value=0.0)
                )
            if fts_table.num_rows > 0:
                score_i = fts_table.column_names.index("_score")
                orig_scores = fts_table.column(score_i)
                orig_fts_rowids = fts_table.column(_ROW_ID)
                fts_table = fts_table.set_column(
                    score_i, fts_table.field(score_i), _normalize_scores(orig_scores, tie_value=1.0)
                )
            results = _check_reranker_result(
                self._reranker.rerank_hybrid(self._query_text(), vec_table, fts_table), "rerank_hybrid"
            )
            results = _restore_score(results, "_distance", orig_distances, orig_vec_rowids)
            results = _restore_score(results, "_score", orig_scores, orig_fts_rowids)
            results = results.slice(0, wanted)
            if postfilter:
                results = self._postfilter_table(results)
        elif vector is not None:
            if not callable(getattr(self._reranker, "rerank_vector", None)):
                raise TypeError(f"{type(self._reranker).__name__} does not implement rerank_vector")
            vec_query = {k: v for k, v in query.items() if k not in drop_keys}
            if self._range == (None, None):
                vec_table = self._table._search(json.dumps(vec_query).encode(), vector, True)
            else:
                vec_table = self._in_range(vec_query, vector, row_id=True)
            results = _check_reranker_result(
                self._reranker.rerank_vector(self._query_text(), vec_table), "rerank_vector"
            )
            results = results.slice(0, wanted)
        else:
            if not callable(getattr(self._reranker, "rerank_fts", None)):
                raise TypeError(f"{type(self._reranker).__name__} does not implement rerank_fts")
            fts_query = {k: v for k, v in query.items() if k not in drop_keys}
            fts_table = self._table._search(json.dumps(fts_query).encode(), None, True)
            results = _check_reranker_result(self._reranker.rerank_fts(self._query_text(), fts_table), "rerank_fts")
            results = results.slice(0, wanted)
        if self._offset:
            results = results.slice(self._offset, self._limit)
        return self._project_reranked(results)

    def _in_range(self, query: dict[str, Any], vector: array | None, *, row_id: bool | None = None) -> pa.Table:
        lower, upper = self._range
        wanted = query["limit"]
        include_row_id = self._row_id if row_id is None else row_id
        while True:
            found = self._table._search(json.dumps(query).encode(), vector, include_row_id)
            distances = found.column("_distance").to_pylist()  # nearest first
            start = 0 if lower is None else bisect_left(distances, lower)
            stop = len(distances) if upper is None else bisect_left(distances, upper)
            rows = found.slice(start, max(stop - start, 0)).slice(0, wanted)
            if len(rows) == wanted or stop < len(distances) or len(distances) < query["limit"]:
                return rows
            query = {**query, "limit": min(query["limit"] * 4, _MAX_LIMIT)}

    def to_batches(self, batch_size: int | None = None) -> pa.RecordBatchReader:
        """The result in batches. The search itself runs at once, not batch by batch."""
        return self.to_arrow().to_reader(batch_size)

    def to_list(self) -> list[dict[str, Any]]:
        return self.to_arrow().to_pylist()

    def to_pandas(self) -> Any:
        return self.to_arrow().to_pandas()

    to_df = to_pandas

    def to_polars(self) -> Any:
        import polars

        return polars.from_arrow(self.to_arrow())

    def to_pydantic(self, model: type) -> list:
        """Rows as instances of a pydantic model, one per row."""
        return [model(**{k: v for k, v in row.items() if k in model.model_fields}) for row in self.to_list()]
