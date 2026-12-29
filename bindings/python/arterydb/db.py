"""Databases: a directory of tables."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa

from . import _arrow, _handles, _native
from .exceptions import NotFoundError
from .table import Table

if TYPE_CHECKING:
    from .pydantic import LanceModel


def _normalize_uri(uri: str | os.PathLike) -> str:
    text = os.fspath(uri)
    if text.startswith("file://"):
        from urllib.parse import unquote, urlparse

        parsed = urlparse(text)
        if parsed.netloc not in ("", "localhost"):
            raise ValueError(f"file:// URI must name this machine, not {parsed.netloc!r}")
        return unquote(parsed.path)
    if text.startswith("s3://"):
        return text
    if "://" in text:
        raise ValueError(f"ArteryDB does not open {text!r}; use a local path, file:// or s3://")
    return str(Path(text).expanduser().resolve())


def connect(
    uri: str | os.PathLike,
    *,
    auto_optimize: bool = True,
    storage_options: dict[str, str] | None = None,
    verify_on_open: bool = False,
) -> "DBConnection":
    """Opens a local directory, `file://` URI or `s3://bucket/prefix` database.

    `storage_options` passes S3 credentials, endpoint, `allow_http`, `cache_dir` and other options.
    Tables run `optimize` by themselves, on one thread in the background, once 10,000 new rows wait for it.
    `auto_optimize=False` leaves that to you. It counts for a table that is not open in this process yet.
    `verify_on_open=True` reads every live segment and checks every section checksum while opening each table,
    failing immediately with a corrupt error if any byte is damaged; by default opening checks only the log,
    manifest and segment headers.
    """
    return DBConnection(_normalize_uri(uri), auto_optimize, storage_options, verify_on_open)


class DBConnection:
    def __init__(
        self,
        uri: str,
        auto_optimize: bool = True,
        storage_options: dict[str, str] | None = None,
        verify_on_open: bool = False,
    ):
        self.uri = uri
        self._db = _handles.Database(uri, auto_optimize, storage_options, verify_on_open)

    def table_names(self, page_token: str | None = None, limit: int | None = None) -> list[str]:
        """Table names, sorted: all of them, or the first `limit` after `page_token`."""
        if limit is not None and limit < 0:
            raise ValueError(f"limit must not be negative, not {limit}")
        result = _native.call_out("artery_table_names", self._db.raw)
        names = json.loads(_native.take_result(result))
        if page_token is not None:
            names = [name for name in names if name > page_token]
        return names[:limit]

    def list_tables(self) -> list[str]:
        return self.table_names()

    def create_table(
        self,
        name: str,
        data: Any = None,
        schema: "pa.Schema | type[LanceModel] | None" = None,
        mode: str = "create",
        exist_ok: bool = False,
        on_bad_vectors: str = "error",
        fill_value: float = 0.0,
    ) -> Table:
        """Creates a table from rows, a schema, or both.

        `data` is a list of dictionaries, a pandas or polars frame, or Arrow data. With
        `mode="overwrite"` they take the place of an existing table in one step, so a crash or a failure
        leaves the old table or the new one, whole.
        `on_bad_vectors` is for vectors that are missing, have the wrong length, or hold a NaN: `error`,
        `drop` the row, `fill` the gaps with `fill_value`, or store `null`.

        A vector field's metadata may set `artery.encoding` (`f32`, `f16`, `i8`, `bit`) and
        `artery.metric` (`l2`, `cosine`, `dot`). A uint8 vector has neither: it is compared by `hamming`.
        """
        if mode not in ("create", "overwrite"):
            raise ValueError(f"mode must be 'create' or 'overwrite', not {mode!r}")
        if data is None and schema is None:
            raise ValueError("Either data or schema must be provided")
        if exist_ok and mode == "create" and name in self:
            return self.open_table(name)
        schema = None if schema is None else _arrow.as_schema(schema)
        if data is None:
            rows = _arrow.stored_schema(schema).empty_table()
        else:
            meta_schema = schema if schema is not None else (data.schema if isinstance(data, pa.Table) else None)
            if meta_schema is not None:
                data = _arrow.embed_data(data, meta_schema)
            rows = _arrow.to_table(data, schema, on_bad_vectors, fill_value)
        buffer, arguments = _native.rows(rows)
        make = _handles.replace if mode == "overwrite" else _handles.create
        handle = make(self._db, name, arguments)
        del buffer
        return Table(self, _handles.SharedTable(self._db, name, handle))

    def open_table(self, name: str) -> Table:
        return Table(self, _handles.SharedTable(self._db, name, _handles.open_table(self._db, name)))

    def drop_table(self, name: str, ignore_missing: bool = False) -> None:
        try:
            _handles.drop(self._db, name)
        except NotFoundError:
            if not ignore_missing:
                raise

    def drop_all_tables(self) -> None:
        for name in self.table_names():
            self.drop_table(name)

    def close(self) -> None:
        """Closes the database handle. Calling it again does nothing."""
        self._db.close()

    def __getitem__(self, name: str) -> Table:
        return self.open_table(name)

    def __contains__(self, name: str) -> bool:
        return name in self.table_names()

    def __iter__(self) -> Iterator[str]:
        return iter(self.table_names())

    def __len__(self) -> int:
        return len(self.table_names())

    def __repr__(self) -> str:
        return f"DBConnection(uri={self.uri!r})"
