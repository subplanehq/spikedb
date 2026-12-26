"""Opt-in verification of every segment section while opening a table."""

import asyncio
import struct

import pytest

import arterydb
from arterydb.exceptions import CorruptError


def rows():
    return [{"id": i, "text": f"row {i} unmistakable", "vector": [float(i), 1.0]} for i in range(20)]


def corrupt_segment(root):
    """Flip a byte in the middle of a non-schema section of the first segment."""
    segment = next(root.rglob("seg-*.art"))
    data = bytearray(segment.read_bytes())
    assert data[:8] == b"ARTERY1\x00"
    count = struct.unpack_from("<I", data, 12)[0]
    for i in range(count):
        kind, _field, offset, length = struct.unpack_from("<IIQQ", data, 64 + i * 40)
        if kind != 1 and length > 0:  # anything but the schema section
            data[offset + length // 2] ^= 0x10
            segment.write_bytes(bytes(data))
            return
    raise AssertionError("no non-schema section in segment")


def make_table(path):
    db = arterydb.connect(path, auto_optimize=False)
    table = db.create_table("t", rows())
    table.optimize()
    table.close()


def test_verify_on_open_catches_damage_but_default_open_skips_sections(tmp_path):
    path = tmp_path / "db"
    make_table(path)
    corrupt_segment(path)

    lazy = arterydb.connect(path, auto_optimize=False)
    opened = lazy.open_table("t")  # default verify_on_open=False does not read sections
    with pytest.raises(CorruptError):
        opened.verify()
    opened.close()

    strict = arterydb.connect(path, auto_optimize=False, verify_on_open=True)
    with pytest.raises(CorruptError):
        strict.open_table("t")


def test_verify_on_open_accepts_a_sound_table(tmp_path):
    path = tmp_path / "db"
    make_table(path)
    db = arterydb.connect(path, auto_optimize=False, verify_on_open=True)
    table = db.open_table("t")
    table.verify()
    assert table.count_rows() == 20
    table.close()


def test_verify_on_open_async(tmp_path):
    path = tmp_path / "db"
    make_table(path)
    corrupt_segment(path)

    async def run():
        lazy = await arterydb.connect_async(path, auto_optimize=False)
        opened = await lazy.open_table("t")
        with pytest.raises(CorruptError):
            await opened.verify()
        opened.close()

        strict = await arterydb.connect_async(path, auto_optimize=False, verify_on_open=True)
        with pytest.raises(CorruptError):
            await strict.open_table("t")

    asyncio.run(run())
