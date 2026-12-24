"""Loads the ArteryDB shared library. The rest of the package calls C only through this module."""

import ctypes
import os
import sys
from pathlib import Path

ABI_VERSION = 1

_NAME = "libarterydb.dylib" if sys.platform == "darwin" else "libarterydb.so"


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
    return lib
