"""Tables: rows in, searches out."""

import json
from array import array
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pyarrow as pa

from . import _arrow, _handles, _native
from .exceptions import InvalidInputError
from .query import METRICS, QueryBuilder

if TYPE_CHECKING:
    from .db import DBConnection


@dataclass(frozen=True)
class DeleteResult:
    num_deleted_rows: int


class Table:
    """Made by `DBConnection.create_table` and `open_table`. Safe to use from several threads."""

    def __init__(self, db: "DBConnection", shared: _handles.SharedTable):
        self._db = db
        self._shared = shared

    @property
    def name(self) -> str:
        return self._shared.name

    @property
    def schema(self) -> pa.Schema:
        with self._shared.use() as table:
            result = _native.call_handle("artery_table_schema", table)
        return _native.take_table(result).schema

    def count_rows(self, filter: str | None = None) -> int:
        with self._shared.use() as table:
            return _native.call_out("artery_table_count", table, *_native.text(filter or ""))

    def add(self, data: Any, mode: str = "append") -> None:
        """Appends rows, or replaces every row with `mode="overwrite"`."""
        if mode not in ("append", "overwrite"):
            raise ValueError(f"mode must be 'append' or 'overwrite', not {mode!r}")
        rows = _arrow.to_table(data, self.schema)
        if mode == "overwrite":
            self._db.create_table(self.name, rows, mode="overwrite")
            return
        buffer, arguments = _native.rows(rows)
        with self._shared.use() as table:
            _native.call("artery_table_add", table, *arguments)
        del buffer

    def delete(self, where: str) -> DeleteResult:
        """Deletes the rows matching a SQL condition."""
        with self._shared.use() as table:
            return DeleteResult(_native.call_out("artery_table_delete", table, *_native.text(where)))

    def optimize(self) -> None:
        """Indexes the rows added since the last call. Until then searches scan them."""
        with self._shared.use() as table:
            _native.call("artery_table_optimize", table)

    def create_index(
        self,
        metric: str | None = None,
        num_partitions: int | None = None,
        num_sub_vectors: int | None = None,
        vector_column_name: str | None = None,
        replace: bool = True,
        *,
        encoding: str | None = None,
        filter_column: str | None = None,
    ) -> None:
        """Rebuilds the vector index, optionally with another metric or encoding.

        `metric` is `l2`, `cosine` or `dot`, and `encoding` is `f32`, `f16`, `i8` or `bit`. Left out,
        each keeps its value.

        `filter_column` names a column you often filter on with `=`. Vector searches with such a filter
        get faster, for about 60 bytes a row and a slower `optimize`. It stays on until you pass `""`.

        `num_partitions`, `num_sub_vectors` and `replace` are accepted because
        LanceDB code passes them, and do nothing: there is one graph index per vector column.
        """
        if metric is not None and metric.lower() not in METRICS:
            raise ValueError(f"metric must be one of {', '.join(METRICS)}, not {metric!r}")
        options = {"column": vector_column_name, "metric": metric and metric.lower(), "encoding": encoding, "filter_column": filter_column}
        raw = json.dumps({k: v for k, v in options.items() if v is not None}).encode()
        with self._shared.use() as table:
            _native.call("artery_table_create_index", table, raw, len(raw))

    def create_fts_index(self, field_names: str, *, replace: bool = False) -> None:
        """Indexes new rows for text search. Every string column is indexed, so this only checks the name."""
        field = self.schema.field(field_names) if field_names in self.schema.names else None
        if field is None or not pa.types.is_string(field.type):
            raise InvalidInputError(f"'{field_names}' is not a string column")
        self.optimize()

    def close(self) -> None:
        """Closes the table for every user in this process. Using it again reopens it."""
        self._shared.close()

    def search(
        self,
        query: Any = None,
        vector_column_name: str | None = None,
        query_type: str = "auto",
        fts_columns: str | list[str] | None = None,
    ) -> QueryBuilder:
        """Starts a search: by vector, by text, by both, or over all rows if `query` is `None`.

        `query_type` is `vector`, `fts`, `hybrid`, or `auto`, which takes a string as text and
        anything else as a vector. A hybrid search takes both parts from the builder:
        `table.search(query_type="hybrid").vector(v).text("words")`.
        """
        return QueryBuilder(self, query, vector_column_name, query_type, fts_columns)

    def head(self, n: int = 5) -> pa.Table:
        return self.search().limit(n).to_arrow() if n > 0 else self.schema.empty_table()

    def to_arrow(self) -> pa.Table:
        return self.search().to_arrow()

    def to_pandas(self) -> Any:
        return self.to_arrow().to_pandas()

    def _search(self, query: bytes, vector: array | None) -> pa.Table:
        with self._shared.use() as table:
            if vector is None:
                result = _native.call_handle("artery_table_search", table, query, len(query))
            else:
                result = _native.call_handle(
                    "artery_table_search_vector", table, query, len(query), *vector.buffer_info()
                )
        return _native.take_table(result)

    def __len__(self) -> int:
        return self.count_rows()

    def __repr__(self) -> str:
        return f"Table(name={self.name!r}, db={self._db!r})"
