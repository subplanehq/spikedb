import pytest

from arterydb import _native


def test_loads_the_library_built_from_this_repository():
    assert _native.load().artery_abi_version() == _native.ABI_VERSION


def test_refuses_a_library_with_another_abi_version(monkeypatch):
    monkeypatch.setattr(_native, "ABI_VERSION", _native.ABI_VERSION + 1)
    with pytest.raises(ImportError, match="ABI version"):
        _native.load()
