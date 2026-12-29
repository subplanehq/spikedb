"""Open library handles, shared so that one process opens each table once.

LanceDB code opens the same table many times over. A handle holds memory of its own, and on Windows a
table can be open only once, so every `Table` for one directory shares one handle, which closes with
its last user. The library takes calls on it from several threads at once.
"""

import contextlib
import functools
import json
import os
import threading
import weakref
from collections.abc import Iterator

from . import _native
from .exceptions import ArteryError, LockedError


class Database:
    """A connected database. A forked child connects again, because a thread it does not have may have
    been using the parent's handle, which then stays in use there."""

    def __init__(
        self,
        path: str,
        auto_optimize: bool = True,
        storage_options: dict[str, str] | None = None,
        verify_on_open: bool = False,
    ):
        self.path, self._auto_optimize, self._storage_options, self._verify_on_open = (
            path,
            auto_optimize,
            storage_options,
            verify_on_open,
        )
        self.key = path if "://" not in path else f"{path}\0{json.dumps(storage_options or {}, sort_keys=True)}"
        self._connect()

    def _connect(self) -> None:
        self._process = os.getpid()
        if self._storage_options is not None or self.path.startswith(("s3://", "file://")):
            options = json.dumps(self._storage_options or {})
            raw = _native.call_out(
                "artery_connect_with", *_native.text(self.path), *_native.text(options)
            )
        else:
            raw = _native.call_out("artery_connect", *_native.text(self.path))
        self._raw = raw
        self._finalizer = weakref.finalize(self, _native.call, "artery_disconnect", raw)
        try:
            if not self._auto_optimize:
                _native.call("artery_set_auto_optimize", raw, 0)
            if self._verify_on_open:
                _native.call("artery_set_verify_on_open", raw, 1)
        except BaseException:
            self._raw = 0
            with contextlib.suppress(Exception):
                self._finalizer()
            raise

    def close(self) -> None:
        """Disconnects the database. Calling it again does nothing."""
        finalizer = getattr(self, "_finalizer", None)
        if finalizer is not None and finalizer.alive:
            try:
                if self._process == os.getpid():
                    finalizer()
                else:
                    finalizer.detach()
            finally:
                self._raw = 0

    @property
    def raw(self) -> int:
        if self._process != os.getpid():
            with _registry:
                if self._process != os.getpid():
                    self._finalizer.detach()
                    self._connect()
        return self._raw


def _close(key: "_Key", raw: int, released: threading.Event) -> None:
    try:
        _native.call("artery_table_close", raw)
    finally:
        if _closing.get(key) is released:
            del _closing[key]
        released.set()


class OpenTable:
    """One open table. Every call on `raw` is made between `begin` and `end`."""

    def __init__(self, key: "_Key", raw: int):
        self.raw = raw
        self.closed = False
        self._calls = 0
        self._changed = threading.Condition()
        self._released = _closing[key] = threading.Event()
        self._finalizer = weakref.finalize(self, _close, key, raw, self._released)
        _tables.add(self)

    def begin(self) -> bool:
        """Whether a call may start. If not, the table is closed: open it again."""
        with self._changed:
            self._calls += not self.closed
            return not self.closed

    def end(self) -> None:
        with self._changed:
            self._calls -= 1
            if self.closed and not self._calls:
                self._changed.notify_all()

    def close(self) -> None:
        """Waits for the calls under way, so that none meets a table dropped or created after this."""
        with self._changed:
            self.closed = True
            while self._calls:
                self._changed.wait()
        self._finalizer()
        self._released.wait()

    def close_after_fork(self) -> None:
        """Closes without waiting for threads, because the child has none of them."""
        self.closed = True
        self._calls = 0
        self._changed = threading.Condition()
        with contextlib.suppress(ArteryError):
            self._finalizer()


_tables: weakref.WeakSet[OpenTable] = weakref.WeakSet()


_Key = tuple[object, ...]
_open: weakref.WeakValueDictionary[_Key, OpenTable] = weakref.WeakValueDictionary()
_closing: dict[_Key, threading.Event] = {}
_registry = threading.RLock()


def _current(key: _Key) -> OpenTable | None:
    """The open handle, or `None` once the library has none. Call with `_registry` held."""
    table = _open.get(key)
    if table is not None and not table.closed:
        return table
    if released := _closing.get(key):
        released.wait()
    return None


def create(db: Database, name: str, arguments: tuple[int, int]) -> OpenTable:
    with _registry:
        raw = _native.call_out("artery_create_table", db.raw, *_native.text(name), *arguments)
        table = _open[db.key, name] = OpenTable((db.key, name), raw)
        return table


def replace(db: Database, name: str, arguments: tuple[int, int]) -> OpenTable:
    """Creates a table, in place of the one with this name if there is one.

    The table is the old one or the new one at any moment, whatever crashes.
    """
    key = (db.key, name)
    make = functools.partial(_native.call_out, "artery_replace_table", db.raw, *_native.text(name), *arguments)
    with _registry:
        table = _current(key)
        try:
            raw = make()
        except LockedError:
            if table is None:
                raise
            table.close()
            table, raw = None, make()
        if table is not None and not table.closed:
            _native.call("artery_table_close", raw)
            return table
        table = _open[key] = OpenTable(key, raw)
        return table


def open_table(db: Database, name: str) -> OpenTable:
    key = (db.key, name)
    with _registry:
        table = _current(key)
        if table is None:
            raw = _native.call_out("artery_open_table", db.raw, *_native.text(name))
            table = _open[key] = OpenTable(key, raw)
        return table


def drop(db: Database, name: str) -> None:
    with _registry:
        table = _current((db.key, name))
        if table is not None:
            table.close()
        _native.call("artery_drop_table", db.raw, *_native.text(name))


def _after_fork_in_child() -> None:
    """Lets go of what the parent had open, so that the child opens tables itself when it uses them.

    Every lock is replaced, because a thread that does not exist here may have held it.
    """
    global _registry
    _registry = threading.RLock()
    for table in list(_tables):
        table.close_after_fork()
    _open.clear()
    _closing.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


def _json(options: dict) -> tuple[bytes, int]:
    raw = json.dumps(options).encode()
    return raw, len(raw)


def open_branch(db: Database, name: str, branch: str, version: int | None = None) -> OpenTable:
    """Opens a branch handle through the table's main handle, pinned if `version` is given."""
    main = open_table(db, name)
    options: dict = {"name": branch}
    if version is not None:
        options["version"] = version
    raw, length = _json(options)
    with SharedTable(db, name, main).use() as handle:
        opened = _native.call_out("artery_table_checkout_branch", handle, raw, length)
    key = (db.key, name, branch, version, opened)
    return OpenTable(key, opened)


def from_branch_handle(db: Database, name: str, branch: str, handle: int) -> OpenTable:
    """Wraps the handle a branch creation or checkout already opened."""
    return OpenTable((db.key, name, branch, None, handle), handle)


class SharedTable:
    """A name that resolves to the open handle, reopening after another user dropped and recreated it.

    With `version`, the handle is this object's own, of that version of the table. With `branch`, it
    is scoped to that branch instead of main.
    """

    def __init__(
        self, db: Database, name: str, table: OpenTable, version: int | None = None, branch: str | None = None
    ):
        self.db, self.name, self._table, self.version, self.branch = db, name, table, version, branch

    def at(self, version: int) -> "SharedTable":
        """The same table as it was at `version`."""
        return SharedTable(self.db, self.name, self._open(version), version, self.branch)

    def _open(self, version: int | None) -> OpenTable:
        if self.branch is not None:
            return open_branch(self.db, self.name, self.branch, version)
        table = open_table(self.db, self.name)
        if version is None:
            return table
        with SharedTable(self.db, self.name, table).use() as raw:
            old = _native.call_out("artery_table_open_version", raw, version)
        return OpenTable((self.db.key, f"{self.name}/{old}"), old)

    @contextlib.contextmanager
    def use(self) -> Iterator[int]:
        while True:
            table = self._table
            if table.begin():
                try:
                    yield table.raw
                finally:
                    table.end()
                return
            self._table = self._open(self.version)

    def close(self) -> None:
        self._table.close()
