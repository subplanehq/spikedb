"""What a disk holds after a power loss, worked out from the changes `disk.c` wrote down.

Nothing is assumed that a file system does not promise. Until a file is flushed, each 512-byte sector
written to it may or may not be there. Until a directory is flushed, each name made, renamed or removed
in it may or may not be, whatever happened to the others. Flushing a file does not flush its name.
"""

import os
import random
import struct
from dataclasses import dataclass, field
from pathlib import Path

SECTOR = 512


@dataclass
class Change:
    op: str
    path: str
    second: str
    at: int
    data: bytes


def read_trace(path: Path) -> list[Change]:
    raw = path.read_bytes()
    changes, at = [], 0
    while at < len(raw):
        op, a, b, offset, n = struct.unpack_from("<cIIQI", raw, at)
        at += 21
        name, second, data = raw[at : at + a], raw[at + a : at + a + b], raw[at + a + b : at + a + b + n]
        at += a + b + n
        changes.append(Change(op.decode(), name.decode(), second.decode(), offset, data))
    return changes


@dataclass
class File:
    flushed: bytearray = field(default_factory=bytearray)
    # (offset, bytes), or (length, None) for a cut.
    pending: list[tuple[int, bytes | None]] = field(default_factory=list)


class Folder:
    pass


def _write(content: bytearray, at: int, data: bytes) -> None:
    if len(content) < at + len(data):
        content.extend(bytes(at + len(data) - len(content)))
    content[at : at + len(data)] = data


def _cut(content: bytearray, size: int) -> None:
    if size < len(content):
        del content[size:]
    else:
        content.extend(bytes(size - len(content)))


def _parent(path: str) -> str:
    return path.rpartition("/")[0]


class Disk:
    def __init__(self):
        self.now: dict[str, File | Folder] = {"": Folder()}
        self.flushed: dict[str, File | Folder] = {"": Folder()}
        # Changes to names, each a list of (path, what is there or None).
        self.pending: list[list[tuple[str, File | Folder | None]]] = []

    def _name(self, *entries: tuple[str, File | Folder | None]) -> None:
        self.pending.append(list(entries))
        _apply(self.now, entries)

    def change(self, c: Change) -> None:
        match c.op:
            case "C":
                self._name((c.path, File()))
            case "M":
                self._name((c.path, Folder()))
            case "U":
                self._name((c.path, None))
            case "R":
                # A folder takes along what is in it.
                moved = [p for p in self.now if p == c.path or p.startswith(c.path + "/")]
                self._name(*[e for p in moved for e in ((p, None), (c.second + p[len(c.path) :], self.now[p]))])
            case "W":
                self.now[c.path].pending.append((c.at, c.data))
            case "T":
                self.now[c.path].pending.append((c.at, None))
            case "S":
                target = self.now[c.path]
                if isinstance(target, File):
                    for at, data in target.pending:
                        _cut(target.flushed, at) if data is None else _write(target.flushed, at, data)
                    target.pending = []
                else:
                    for entries in self.pending:
                        if _parent(entries[0][0]) == c.path:
                            _apply(self.flushed, entries)
                    self.pending = [e for e in self.pending if _parent(e[0][0]) != c.path]

    def lose_power(self, to: Path, rng: random.Random) -> None:
        """Writes one outcome of losing power now into the empty directory `to`."""
        keep_names, keep_data = rng.choice([0, 0.5, 1]), rng.choice([0, 0.5, 1])
        names = dict(self.flushed)
        for entries in self.pending:
            if rng.random() < keep_names:
                _apply(names, entries)
        for path, there in sorted(names.items()):
            if path == "" or not isinstance(names.get(_parent(path)), Folder):
                continue
            if isinstance(there, Folder):
                (to / path).mkdir(exist_ok=True)
            elif (to / _parent(path)).is_dir():
                (to / path).write_bytes(_survivor(there, keep_data, rng))


def _apply(names: dict, entries) -> None:
    for path, there in entries:
        if there is None:
            names.pop(path, None)
        else:
            names[path] = there


def _survivor(f: File, keep: float, rng: random.Random) -> bytes:
    content = bytearray(f.flushed)
    for at, data in f.pending:
        if data is None:
            if rng.random() < keep:
                _cut(content, at)
            continue
        # The new length can be flushed before the bytes are, which then read as zeros.
        if rng.random() < keep and len(content) < at + len(data):
            _cut(content, at + len(data))
        start = at
        while start < at + len(data):
            end = min(at + len(data), (start // SECTOR + 1) * SECTOR)
            if rng.random() < keep:
                _write(content, start, data[start - at : end - at])
            start = end
    return bytes(content)


def copy_live(disk: Disk, to: Path) -> None:
    """What the files hold if only the process dies."""
    for path, there in sorted(disk.now.items()):
        if path and isinstance(there, Folder):
            os.makedirs(to / path, exist_ok=True)
        elif path:
            content = bytearray(there.flushed)
            for at, data in there.pending:
                _cut(content, at) if data is None else _write(content, at, data)
            (to / path).write_bytes(content)
