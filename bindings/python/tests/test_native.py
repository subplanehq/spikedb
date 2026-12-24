import os
import shutil
import subprocess
import sys

import pytest

from arterydb import _native


def test_loads_the_library_built_from_this_repository():
    assert _native.load().artery_abi_version() == _native.ABI_VERSION


def test_refuses_a_library_with_another_abi_version(monkeypatch):
    monkeypatch.setattr(_native, "ABI_VERSION", _native.ABI_VERSION + 1)
    with pytest.raises(ImportError, match="ABI version"):
        _native.load()


WITHOUT_DATA = """
import sys, arterydb
table = arterydb.connect(sys.argv[1]).open_table("t")
try:
    table.search("天气", query_type="fts").to_list()
except Exception as e:
    assert sys.argv[2] in str(e) and sys.argv[3] in str(e), e
else:
    raise AssertionError("searched without the file")
assert table.count_rows() == 1 and table.search().to_list() == [{"text": "北京天气"}]
"""


def test_words_by_dictionary_need_the_file_beside_the_library(tmp_path):
    import arterydb

    table = arterydb.connect(tmp_path / "db").create_table("t", data=[{"text": "北京天气"}])
    table.create_fts_index("text", base_tokenizer="icu")
    assert table.search("天气", query_type="fts").to_list() and not table.search("天", query_type="fts").to_list()
    library = shutil.copy(_native._find(), tmp_path)
    data = tmp_path / "arterydb-icu-1.dat"
    for damage, error in ((None, "comes with ArteryDB"), (b"no", "is damaged")):
        if damage:
            data.write_bytes(damage)
        subprocess.run(
            [sys.executable, "-c", WITHOUT_DATA, tmp_path / "db", error, data.name],
            env={**os.environ, "ARTERYDB_LIBRARY": str(library), "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONUTF8": "1"},
            check=True,
        )
