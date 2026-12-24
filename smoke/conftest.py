"""Runs every use case on LanceDB and on ArteryDB, and compares how long each took."""

import importlib.util
import statistics
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "bindings" / "python"))

if importlib.util.find_spec("lancedb") is None:
    collect_ignore_glob = ["test_*.py"]

ENGINES = ("lancedb", "arterydb")
# What a missing feature raises. A gap that gives a wrong answer instead says `raises=AssertionError`.
_MISSING = (AttributeError, ImportError, NotImplementedError, TypeError, ValueError)
_times = defaultdict(lambda: defaultdict(list))


def pytest_configure(config):
    # LanceDB warns about the older calls that existing code makes, which are the ones to test.
    config.addinivalue_line("filterwarnings", "ignore::DeprecationWarning")
    config.addinivalue_line("filterwarnings", "ignore::UserWarning")
    config.addinivalue_line(
        "markers",
        "gap(reason, raises): LanceDB does this and ArteryDB does not yet. The test fails once ArteryDB "
        "does, so that the mark is removed.",
    )


def pytest_generate_tests(metafunc):
    if "engine" in metafunc.fixturenames:
        metafunc.parametrize("engine", ENGINES, scope="module")


def pytest_collection_modifyitems(items):
    for item in items:
        gap = item.get_closest_marker("gap")
        if gap and getattr(item, "callspec", None) and item.callspec.params.get("engine") == "arterydb":
            raises = gap.kwargs.get("raises", _MISSING)
            item.add_marker(pytest.mark.xfail(reason=gap.args[0], raises=raises, strict=True))


@pytest.fixture(scope="module")
def lib(engine):
    """The package under test: `lancedb` or `arterydb`."""
    return importlib.import_module(engine)


@pytest.fixture(scope="module")
def shared_db(lib, tmp_path_factory):
    """A database for one file's tests, which only read what its fixtures write."""
    return lib.connect(tmp_path_factory.mktemp("shared"))


@pytest.fixture
def db(lib, tmp_path):
    return lib.connect(tmp_path)


@pytest.fixture
def timed(engine):
    @contextmanager
    def timed(what):
        start = time.perf_counter()
        yield
        _times[what][engine].append((time.perf_counter() - start) * 1000)

    return timed


def pytest_terminal_summary(terminalreporter):
    if not _times:
        return
    terminalreporter.section("time in ms, median / slowest")
    terminalreporter.write_line(f"{'':44}{'lancedb':>20}{'arterydb':>20}")
    for what, engines in _times.items():
        cells = [f"{statistics.median(t):.2f} / {max(t):.2f}" if (t := engines.get(e)) else "" for e in ENGINES]
        terminalreporter.write_line(f"{what:44}{cells[0]:>20}{cells[1]:>20}")
