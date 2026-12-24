"""Loads the ArteryDB shared library. The rest of the package calls C only through this module."""

import ctypes
import functools
import os
import sys
from pathlib import Path

import pyarrow as pa

from .exceptions import BY_CODE, ArteryError

ABI_VERSION = 1

_NAME = "libarterydb.dylib" if sys.platform == "darwin" else "libarterydb.so"

_U64 = ctypes.c_uint64
_SIZE = ctypes.c_size_t
_OUT = ctypes.POINTER(_U64)
_TEXT = (ctypes.c_char_p, _SIZE)
_ROWS = (ctypes.c_void_p, _SIZE)
_FLOATS = (ctypes.c_void_p, _SIZE)

# Every function returning a status, with its argument types; see docs/abi.md.
_STATUS_FUNCTIONS = {
    "artery_connect": (*_TEXT, _OUT),
    "artery_disconnect": (_U64,),
    "artery_table_names": (_U64, _OUT),
    "artery_create_table": (_U64, *_TEXT, *_ROWS, _OUT),
    "artery_open_table": (_U64, *_TEXT, _OUT),
    "artery_drop_table": (_U64, *_TEXT),
    "artery_table_close": (_U64,),
    "artery_table_schema": (_U64, _OUT),
    "artery_table_add": (_U64, *_ROWS),
    "artery_table_delete": (_U64, *_TEXT, _OUT),
    "artery_table_count": (_U64, *_TEXT, _OUT),
    "artery_table_optimize": (_U64,),
    "artery_table_create_index": (_U64, *_TEXT),
    "artery_table_search": (_U64, *_TEXT, _OUT),
    "artery_table_search_vector": (_U64, *_TEXT, *_FLOATS, _OUT),
    "artery_result_free": (_U64,),
}


def _find() -> Path:
    if override := os.environ.get("ARTERYDB_LIBRARY"):
        return Path(override)
    here = Path(__file__).resolve().parent
    candidates = [here / _NAME, here.parents[2] / "target" / _NAME]
    for path in candidates:
        if path.exists():
            return path
    raise ImportError(f"{_NAME} not found; run tools/build.sh or set ARTERYDB_LIBRARY")


def load() -> ctypes.CDLL:
    path = _find()
    lib = ctypes.CDLL(str(path))
    lib.artery_abi_version.restype = ctypes.c_uint32
    lib.artery_abi_version.argtypes = []
    found = lib.artery_abi_version()
    if found != ABI_VERSION:
        raise ImportError(f"{path} has ABI version {found}, expected {ABI_VERSION}")
    for name, argtypes in _STATUS_FUNCTIONS.items():
        function = getattr(lib, name)
        function.restype = ctypes.c_int32
        function.argtypes = argtypes
    lib.artery_last_error.restype = _SIZE
    lib.artery_last_error.argtypes = [ctypes.c_char_p, _SIZE]
    lib.artery_result_data.restype = ctypes.c_void_p
    lib.artery_result_data.argtypes = [_U64, ctypes.POINTER(_SIZE)]
    lib.blood_last_trap_code.restype = ctypes.c_int32
    lib.blood_last_trap_code.argtypes = []
    return lib


@functools.cache
def library() -> ctypes.CDLL:
    return load()


def _last_error(lib: ctypes.CDLL) -> str:
    size = lib.artery_last_error(None, 0)
    buffer = ctypes.create_string_buffer(size)
    lib.artery_last_error(buffer, size)
    return buffer.raw[:size].decode("utf-8", "replace")


def call(name: str, *args) -> None:
    """Calls a status function and raises what it reports."""
    lib = library()
    code = getattr(lib, name)(*args)
    if code != 0:
        raise BY_CODE.get(code, ArteryError)(_last_error(lib) or f"{name} failed with code {code}")


def call_out(name: str, *args) -> int:
    """Like `call`, for functions whose last argument receives a number or handle."""
    out = _U64(0)
    call(name, *args, ctypes.byref(out))
    return out.value


def call_handle(name: str, *args) -> int:
    handle = call_out(name, *args)
    if handle == 0:
        # A trap inside the library returns 0 with the outputs untouched.
        raise ArteryError(f"{name} trapped with code {library().blood_last_trap_code()}")
    return handle


def text(value: str) -> tuple[bytes, int]:
    raw = value.encode("utf-8")
    return raw, len(raw)


def rows(table: pa.Table) -> tuple[pa.Buffer, tuple[int, int]]:
    """`table` as an Arrow stream: the buffer, to keep alive over the call, and its arguments."""
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    buffer = sink.getvalue()
    return buffer, (buffer.address, buffer.size)


def take_result(result: int) -> bytes:
    """Copies a result out and frees it, so nothing Python holds points into the library."""
    lib = library()
    try:
        size = _SIZE(0)
        address = lib.artery_result_data(result, ctypes.byref(size))
        return ctypes.string_at(address, size.value) if address else b""
    finally:
        lib.artery_result_free(result)


def take_table(result: int) -> pa.Table:
    return pa.ipc.open_stream(take_result(result)).read_all()
