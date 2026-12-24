"""Open library handles, shared so that one process opens each table once.

The library locks a table for its writer, but LanceDB code opens the same table many times over.
Every `Table` for one directory therefore shares one handle, which closes with its last user.
"""

import contextlib
import os
import threading
import weakref
from collections.abc import Iterator

from . import _native
from .exceptions import AlreadyExistsError


class Database:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.raw = _native.call_out("artery_connect", *_native.text(path))
        self.close = weakref.finalize(self, _native.call, "artery_disconnect", self.raw)
        _databases.add(self)


_databases: weakref.WeakSet[Database] = weakref.WeakSet()


def _close(key: "_Key", raw: int, released: threading.Event) -> None:
    # Runs wherever the last user lets go, garbage collection included, so it must not wait for
    # `_registry`: whoever holds that may be waiting for `released`.
    try:
        _native.call("artery_table_close", raw)
    finally:
        if _closing.get(key) is released:
            del _closing[key]
        released.set()


class OpenTable:
    """One open table. The library allows one call at a time on a handle, so callers take `lock`."""

    def __init__(self, key: "_Key", raw: int):
        self.lock = threading.Lock()
        self.raw = raw
        released = _closing[key] = threading.Event()
        self._finalizer = weakref.finalize(self, _close, key, raw, released)

    @property
    def closed(self) -> bool:
        return not self._finalizer.alive

    def close(self) -> None:
        with self.lock:
            self._finalizer()


_Key = tuple[str, str]
_open: weakref.WeakValueDictionary[_Key, OpenTable] = weakref.WeakValueDictionary()
# For every handle not yet closed, set once it has let go of the library's lock on the table.
_closing: dict[_Key, threading.Event] = {}
# Reentrant because collecting a dropped table can run a finalizer while this is held.
_registry = threading.RLock()


def _current(key: _Key) -> OpenTable | None:
    """The open handle, or `None` once the library has none. Call with `_registry` held."""
    table = _open.get(key)
    if table is not None and not table.closed:
        return table
    if released := _closing.get(key):
        released.wait()  # another thread is closing the last handle right now
    return None


def _create(db: Database, name: str, arguments: tuple[int, int]) -> OpenTable:
    with db.lock:
        raw = _native.call_out("artery_create_table", db.raw, *_native.text(name), *arguments)
    table = _open[db.path, name] = OpenTable((db.path, name), raw)
    return table


def create(db: Database, name: str, arguments: tuple[int, int], overwrite: bool) -> OpenTable:
    # One hold over drop and create, so no thread here finds the table missing in between.
    with _registry:
        try:
            return _create(db, name, arguments)
        except AlreadyExistsError:
            if not overwrite:
                raise
        drop(db, name)
        return _create(db, name, arguments)


def open_table(db: Database, name: str) -> OpenTable:
    key = (db.path, name)
    with _registry:
        table = _current(key)
        if table is None:
            with db.lock:
                raw = _native.call_out("artery_open_table", db.raw, *_native.text(name))
            table = _open[key] = OpenTable(key, raw)
        return table


def drop(db: Database, name: str) -> None:
    with _registry:
        table = _current((db.path, name))
        if table is not None:
            table.close()
        with db.lock:
            _native.call("artery_drop_table", db.raw, *_native.text(name))


def _after_fork_in_child() -> None:
    """Lets go of what the parent had open, so that the child opens tables itself when it uses them.

    Every lock is replaced, because a thread that does not exist here may have held it.
    """
    global _registry
    _registry = threading.RLock()
    for db in list(_databases):
        db.lock = threading.Lock()
    for table in list(_open.values()):
        table.lock = threading.Lock()
        table.close()
    _open.clear()
    _closing.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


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
