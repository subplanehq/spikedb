"""The async API, as `lancedb.connect_async` returns it.

Each call runs in a worker thread, so the event loop stays free while the library works.
"""

import asyncio
import os
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

import pyarrow as pa

from .db import DBConnection, connect
from .fulltext import FullTextQuery
from .index import IndexConfig, IndexStatistics
from .merge import MergeInsertBuilder, MergeResult
from .query import QueryBuilder, _normalize_ordering
from .table import Table
from .versions import (
    AddColumnsResult,
    AddResult,
    AlterColumnsResult,
    CleanupStats,
    DeleteResult,
    DropColumnsResult,
    Tags,
    UpdateResult,
)


async def connect_async(
    uri: str | os.PathLike,
    *,
    auto_optimize: bool = True,
    storage_options: dict[str, str] | None = None,
    verify_on_open: bool = False,
) -> "AsyncConnection":
    """Takes what `connect` takes."""
    return AsyncConnection(
        await asyncio.to_thread(
            connect,
            uri,
            auto_optimize=auto_optimize,
            storage_options=storage_options,
            verify_on_open=verify_on_open,
        )
    )


class AsyncConnection:
    def __init__(self, db: DBConnection):
        self._db = db

    @property
    def uri(self) -> str:
        return self._db.uri

    async def table_names(self, *, start_after: str | None = None, limit: int | None = None) -> list[str]:
        return await asyncio.to_thread(self._db.table_names, start_after, limit)

    async def create_table(self, name: str, data: Any = None, schema: Any = None, **options: Any) -> "AsyncTable":
        """Takes what `DBConnection.create_table` takes."""
        return AsyncTable(await asyncio.to_thread(self._db.create_table, name, data, schema, **options))

    async def open_table(self, name: str) -> "AsyncTable":
        return AsyncTable(await asyncio.to_thread(self._db.open_table, name))

    async def drop_table(self, name: str, *, ignore_missing: bool = False) -> None:
        await asyncio.to_thread(self._db.drop_table, name, ignore_missing)

    def close(self) -> None:
        """Closes the database handle. Calling it again does nothing."""
        self._db.close()

    async def drop_all_tables(self) -> None:
        await asyncio.to_thread(self._db.drop_all_tables)

    def __repr__(self) -> str:
        return f"AsyncConnection(uri={self.uri!r})"


class AsyncTable:
    def __init__(self, table: Table):
        self._table = table

    @property
    def name(self) -> str:
        return self._table.name

    async def schema(self) -> pa.Schema:
        return await asyncio.to_thread(lambda: self._table.schema)

    async def count_rows(self, filter: str | None = None) -> int:
        return await asyncio.to_thread(self._table.count_rows, filter)

    async def add(self, data: Any, **options: Any) -> AddResult:
        """Takes what `Table.add` takes."""
        return await asyncio.to_thread(self._table.add, data, **options)

    async def delete(self, where: str) -> DeleteResult:
        return await asyncio.to_thread(self._table.delete, where)

    async def update(
        self, updates: dict[str, Any] | None = None, *, where: str | None = None, updates_sql: dict[str, str] | None = None
    ) -> UpdateResult:
        """Takes what `Table.update` takes, with the values first."""
        return await asyncio.to_thread(self._table.update, where, updates, values_sql=updates_sql)

    def merge_insert(self, on: str | list[str]) -> "AsyncMergeInsertBuilder":
        """Takes what `Table.merge_insert` takes. Only `execute` is to be awaited."""
        return AsyncMergeInsertBuilder(self._table, on)

    async def add_columns(self, transforms: Any) -> AddColumnsResult:
        """Takes what `Table.add_columns` takes."""
        return await asyncio.to_thread(self._table.add_columns, transforms)

    async def alter_columns(self, *alterations: dict[str, Any]) -> AlterColumnsResult:
        """Takes what `Table.alter_columns` takes."""
        return await asyncio.to_thread(self._table.alter_columns, *alterations)

    async def drop_columns(self, columns: list[str]) -> DropColumnsResult:
        return await asyncio.to_thread(self._table.drop_columns, columns)

    async def version(self) -> int:
        return await asyncio.to_thread(lambda: self._table.version)

    async def list_versions(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._table.list_versions)

    async def checkout(self, version: int | str) -> None:
        """Takes what `Table.checkout` takes."""
        await asyncio.to_thread(self._table.checkout, version)

    async def checkout_latest(self) -> None:
        self._table.checkout_latest()

    async def restore(self, version: int | str | None = None) -> None:
        """Takes what `Table.restore` takes."""
        await asyncio.to_thread(self._table.restore, version)

    async def cleanup_old_versions(self, older_than: timedelta | None = None) -> CleanupStats:
        """Takes what `Table.cleanup_old_versions` takes."""
        return await asyncio.to_thread(self._table.cleanup_old_versions, older_than)

    @property
    def tags(self) -> "AsyncTags":
        return AsyncTags(self._table.tags)

    async def current_branch(self) -> str | None:
        return await asyncio.to_thread(self._table.current_branch)

    @property
    def branches(self) -> "AsyncBranches":
        return AsyncBranches(self._table.branches)

    async def create_index(self, column: str, *, config: Any = None, **options: Any) -> None:
        """Indexes one column, with a configuration from `arterydb.index` if given."""
        await asyncio.to_thread(self._table.create_index, column, config=config, **options)

    async def embedding_functions(self) -> dict[str, Any]:
        """Mapping from vector column name to its configured `EmbeddingFunctionConfig`."""
        return await asyncio.to_thread(lambda: self._table.embedding_functions)

    async def index_stats(self, index_name: str) -> IndexStatistics | None:
        """Statistics for an index by name (or column name), or `None` if it does not exist."""
        return await asyncio.to_thread(self._table.index_stats, index_name)

    async def list_indices(self) -> list[IndexConfig]:
        return await asyncio.to_thread(self._table.list_indices)

    async def wait_for_index(self, index_names: Iterable[str], timeout: Any = None) -> None:
        """Returns at once: indexes are ready when the call that builds them returns."""

    async def optimize(self, **options: Any) -> None:
        await asyncio.to_thread(self._table.optimize, **options)

    async def verify(self) -> None:
        """Reads the whole table and raises `CorruptError` if any stored byte is damaged."""
        await asyncio.to_thread(self._table.verify)

    async def head(self, n: int = 5) -> pa.Table:
        return await asyncio.to_thread(self._table.head, n)

    async def to_arrow(self) -> pa.Table:
        return await asyncio.to_thread(self._table.to_arrow)

    async def to_pandas(self) -> Any:
        return await asyncio.to_thread(self._table.to_pandas)

    def close(self) -> None:
        self._table.close()

    def query(self) -> "AsyncQuery":
        """Starts a scan. `nearest_to` and `nearest_to_text` make it a search, or together a hybrid one."""
        return AsyncQuery(self._table)

    def vector_search(self, query_vector: Any) -> "AsyncQuery":
        return self.query().nearest_to(query_vector)

    async def search(
        self,
        query: Any = None,
        vector_column_name: str | None = None,
        query_type: str = "auto",
        fts_columns: str | list[str] | None = None,
        *,
        operator: str | None = None,
    ) -> "AsyncQuery":
        """Takes what `Table.search` takes."""
        if query_type == "hybrid":
            if query is None:
                await asyncio.to_thread(
                    self._table.search, None, vector_column_name, query_type, fts_columns, operator=operator
                )
                found = self.query()
                if vector_column_name is not None:
                    found.column(vector_column_name)
                if fts_columns is not None:
                    found._text_column = fts_columns
                return found
            if isinstance(query, str):
                qb = await asyncio.to_thread(
                    self._table.search, query, vector_column_name, query_type, fts_columns, operator=operator
                )
                found = self.query().nearest_to(qb._vector).nearest_to_text(qb._text, fts_columns, operator=operator)
                if "vector_column" in qb._options:
                    found.column(qb._options["vector_column"])
                return found
            if isinstance(query, FullTextQuery):
                column = vector_column_name if vector_column_name is not None else "vector"
                raise ValueError(f"Column '{column}' has no registered embedding function.")
            await asyncio.to_thread(
                self._table.search, query, vector_column_name, query_type, fts_columns, operator=operator
            )
            raise ValueError("Hybrid search requires a text query")
        if isinstance(query, str):
            qb = await asyncio.to_thread(
                self._table.search, query, vector_column_name, query_type, fts_columns, operator=operator
            )
            found = self.query()
            if qb._vector is not None:
                found.nearest_to(qb._vector)
                if "vector_column" in qb._options:
                    found.column(qb._options["vector_column"])
                return found
            return found.nearest_to_text(query, fts_columns, operator=operator)
        prepared = await asyncio.to_thread(
            self._table.search, query, vector_column_name, query_type, fts_columns, operator=operator
        )
        found = self.query()
        if query is None:
            return found
        if isinstance(query, FullTextQuery):
            return found.nearest_to_text(query, fts_columns, operator=operator)
        found.nearest_to(prepared._vector if prepared._vector is not None else query)
        return found if vector_column_name is None else found.column(vector_column_name)

    def __repr__(self) -> str:
        return f"AsyncTable(name={self.name!r})"


class AsyncTags:
    """`Tags`, whose calls are to be awaited."""

    def __init__(self, tags: Tags):
        self._tags = tags

    async def list(self) -> dict[str, dict[str, int]]:
        return await asyncio.to_thread(self._tags.list)

    async def get_version(self, tag: str) -> int:
        return await asyncio.to_thread(self._tags.get_version, tag)

    async def create(self, tag: str, version: int | None = None) -> None:
        await asyncio.to_thread(self._tags.create, tag, version)

    async def update(self, tag: str, version: int) -> None:
        await asyncio.to_thread(self._tags.update, tag, version)

    async def delete(self, tag: str) -> None:
        await asyncio.to_thread(self._tags.delete, tag)


class AsyncBranches:
    """`Branches`, whose calls are to be awaited."""

    def __init__(self, branches: Any):
        self._branches = branches

    async def list(self) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(self._branches.list)

    async def create(
        self,
        name: str,
        from_ref: str | None = None,
        from_version: int | None = None,
        *,
        from_tag: str | None = None,
    ) -> "AsyncTable":
        return AsyncTable(await asyncio.to_thread(self._branches.create, name, from_ref, from_version, from_tag=from_tag))

    async def checkout(self, name: str, version: int | None = None) -> "AsyncTable":
        return AsyncTable(await asyncio.to_thread(self._branches.checkout, name, version))

    async def delete(self, name: str) -> None:
        await asyncio.to_thread(self._branches.delete, name)

    async def diff(self, from_branch: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._branches.diff, from_branch)

    async def cherry_pick(self, from_branch: str, dry_run: bool = False) -> dict[str, Any]:
        return await asyncio.to_thread(self._branches.cherry_pick, from_branch, dry_run)


class AsyncMergeInsertBuilder(MergeInsertBuilder):
    async def execute(self, new_data: Any, *arguments: Any, **options: Any) -> MergeResult:
        return await asyncio.to_thread(super().execute, new_data, *arguments, **options)


class AsyncQuery:
    """Each method returns the query; `to_arrow`, `to_list`, `to_pandas` and `to_polars` run it."""

    def __init__(self, table: Table):
        self._table = table
        self._vector: Any = None
        self._text: str | FullTextQuery | None = None
        self._operator: str | None = None
        self._vector_column: str | None = None
        self._text_column: str | list[str] | None = None
        self._postfilter = False
        self._steps: list[tuple[str, tuple, dict[str, Any]]] = []

    def nearest_to(self, query_vector: Any) -> "AsyncQuery":
        self._vector = query_vector
        return self

    def vector(self, vector: Any) -> "AsyncQuery":
        return self.nearest_to(vector)

    def nearest_to_text(
        self, query: str | FullTextQuery, columns: str | list[str] | None = None, *, operator: str | None = None
    ) -> "AsyncQuery":
        self._text, self._text_column, self._operator = query, columns, operator
        return self

    def text(self, text: str | FullTextQuery) -> "AsyncQuery":
        return self.nearest_to_text(text, self._text_column, operator=self._operator)

    def column(self, column: str) -> "AsyncQuery":
        """The vector column to search."""
        self._vector_column = column
        return self

    def _step(self, method: str, *arguments: Any, **options: Any) -> "AsyncQuery":
        self._steps.append((method, arguments, options))
        return self

    def where(self, predicate: str) -> "AsyncQuery":
        return self._step("where", predicate)

    def postfilter(self) -> "AsyncQuery":
        self._postfilter = True
        return self

    def limit(self, limit: int) -> "AsyncQuery":
        return self._step("limit", limit)

    def offset(self, offset: int) -> "AsyncQuery":
        return self._step("offset", offset)

    def order_by(self, ordering: Any = None) -> "AsyncQuery":
        normalized = _normalize_ordering(ordering)
        return self._step("order_by", normalized)

    def select(self, columns: list[str] | dict[str, str]) -> "AsyncQuery":
        return self._step("select", columns)

    def with_row_id(self) -> "AsyncQuery":
        return self._step("with_row_id")

    def distance_type(self, distance_type: str) -> "AsyncQuery":
        return self._step("distance_type", distance_type)

    def distance_range(self, lower_bound: float | None = None, upper_bound: float | None = None) -> "AsyncQuery":
        return self._step("distance_range", lower_bound, upper_bound)

    def ef(self, ef: int) -> "AsyncQuery":
        return self._step("ef", ef)

    def nprobes(self, nprobes: int) -> "AsyncQuery":
        return self._step("nprobes", nprobes)

    def refine_factor(self, refine_factor: int) -> "AsyncQuery":
        return self._step("refine_factor", refine_factor)

    def fast_search(self) -> "AsyncQuery":
        return self

    def bypass_vector_index(self) -> "AsyncQuery":
        return self

    def rerank(self, reranker: Any = None, *, query_string: str | None = None) -> "AsyncQuery":
        return self._step("rerank", reranker, query_string=query_string)

    def _build(self) -> QueryBuilder:
        if self._vector is not None and self._text is not None:
            query = self._table.search(None, self._vector_column, "hybrid", self._text_column)
            query.vector(self._vector).text(self._text)
            if self._operator is not None:
                query.operator(self._operator)
        elif self._vector is not None:
            query = self._table.search(self._vector, self._vector_column, "vector")
        elif self._text is not None:
            query = self._table.search(self._text, None, "fts", self._text_column, operator=self._operator)
        else:
            query = self._table.search()
        for method, arguments, options in self._steps:
            if method == "where" and self._postfilter:
                query.where(*arguments, prefilter=False)
            else:
                getattr(query, method)(*arguments, **options)
        return query

    async def _run(self, method: str, *arguments: Any) -> Any:
        return await asyncio.to_thread(lambda: getattr(self._build(), method)(*arguments))

    async def to_arrow(self) -> pa.Table:
        return await self._run("to_arrow")

    async def to_list(self) -> list[dict[str, Any]]:
        return await self._run("to_list")

    async def to_pandas(self) -> Any:
        return await self._run("to_pandas")

    async def to_polars(self) -> Any:
        return await self._run("to_polars")

    async def to_pydantic(self, model: type) -> list:
        return await self._run("to_pydantic", model)
