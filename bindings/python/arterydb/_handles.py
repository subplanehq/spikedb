"""Open library handles, shared so that one process opens each table once.

The library locks a table for its writer, but LanceDB code opens the same table many times over.
Every `Table` for one directory therefore shares one handle, which closes with its last user.
"""

import contextlib
import threading
import weakref
from collections.abc import Iterator

from . import _native


class Database:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.raw = _native.call_handle("artery_connect", *_native.text(path))
        self.close = weakref.finalize(self, _native.call, "artery_disconnect", self.raw)


def _close(raw: int, released: threading.Event) -> None:
    try:
        _native.call("artery_table_close", raw)
    finally:
        released.set()


class OpenTable:
    """One open table. The library allows one call at a time on a handle, so callers take `lock`."""

    def __init__(self, raw: int):
        self.lock = threading.Lock()
        self.raw = raw
        self.released = threading.Event()
        self._finalizer = weakref.finalize(self, _close, raw, self.released)

    @property
    def closed(self) -> bool:
        return not self._finalizer.alive

    def close(self) -> None:
        with self.lock:
            self._finalizer()


_Key = tuple[str, str]
_open: weakref.WeakValueDictionary[_Key, OpenTable] = weakref.WeakValueDictionary()
# Set once the last handle opened for a key has let go of the library's lock on the table.
_released: dict[_Key, threading.Event] = {}
# Reentrant because collecting a dropped table can run a finalizer while this is held.
_registry = threading.RLock()


def _register(key: _Key, raw: int) -> OpenTable:
    table = OpenTable(raw)
    _open[key] = table
    _released[key] = table.released
    return table


def create(db: Database, name: str, arguments: tuple[int, int]) -> OpenTable:
    with _registry, db.lock:
        raw = _native.call_handle("artery_create_table", db.raw, *_native.text(name), *arguments)
        return _register((db.path, name), raw)


def open_table(db: Database, name: str) -> OpenTable:
    key = (db.path, name)
    while True:
        with _registry:
            table = _open.get(key)
            if table is not None and not table.closed:
                return table
            released = _released.get(key)
            if released is None or released.is_set():
                with db.lock:
                    raw = _native.call_handle("artery_open_table", db.raw, *_native.text(name))
                return _register(key, raw)
        # Another thread is closing the last handle right now.
        released.wait()


def drop(db: Database, name: str) -> None:
    with _registry:
        table = _open.pop((db.path, name), None)
        if table is not None:
            table.close()
        with db.lock:
            _native.call("artery_drop_table", db.raw, *_native.text(name))


class SharedTable:
    """A name that resolves to the open handle, reopening after another user dropped and recreated it."""

    def __init__(self, db: Database, name: str, table: OpenTable):
        self.db, self.name, self._table = db, name, table

    @contextlib.contextmanager
    def use(self) -> Iterator[int]:
        while True:
            table = self._table
            with table.lock:
                if not table.closed:
                    yield table.raw
                    return
            self._table = open_table(self.db, self.name)

    def close(self) -> None:
        self._table.close()
