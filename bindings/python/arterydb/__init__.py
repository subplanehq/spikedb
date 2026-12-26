"""Embedded vector and hybrid search with the LanceDB API: `import arterydb as lancedb`."""

import os as _os

from . import _native
from .db import DBConnection, connect
from .query import QueryBuilder
from .merge import MergeInsertBuilder, MergeResult
from .table import Table
from .versions import CleanupStats, DeleteResult, UpdateResult

_native.preload()

__version__ = "0.0.1"

__all__ = [
    "CleanupStats",
    "DBConnection",
    "DeleteResult",
    "MergeInsertBuilder",
    "MergeResult",
    "QueryBuilder",
    "Table",
    "UpdateResult",
    "connect",
    "connect_async",
]


async def connect_async(  # noqa: F821
    uri: "str | _os.PathLike",
    *,
    auto_optimize: bool = True,
    storage_options: "dict[str, str] | None" = None,
    verify_on_open: bool = False,
) -> "aio.AsyncConnection":
    """Opens the database directory at `uri` for async code, creating it if needed."""
    from .aio import connect_async  # here, so that `import arterydb` does not load asyncio

    return await connect_async(
        uri, auto_optimize=auto_optimize, storage_options=storage_options, verify_on_open=verify_on_open
    )
