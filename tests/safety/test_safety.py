"""Loses power, kills the process, fills the disk and damages files under the Python and Node packages.

The storage package has such tests of its own on a simulated disk. These run what people install, on
real files. Linux only: `disk.c` is preloaded.
"""

import errno
import json
import multiprocessing
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from check import allowed, answers, check, check_all_reads  # noqa: E402
from disk import Disk, copy_live, read_trace  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="needs LD_PRELOAD")

PYTHON = [sys.executable, str(HERE / "session.py")]
NODE = ["node", str(HERE / "session.mjs")]
PACKAGES = pytest.mark.parametrize("package", [PYTHON, NODE], ids=["python", "node"])

# No two states have the same number of rows, so that a count tells which one it is. The first segment
# is large enough to get a graph.
STEPS = [
    ["create", 0, 1100],
    ["add", 1100, 1103],
    ["optimize"],
    ["delete", 5, 9],
    ["add", 1103, 1120],
    ["index", {"metric": "cosine", "encoding": "i8"}],
    ["reopen"],
    ["add", 1120, 1125],
    ["delete", 0, 700],
    ["optimize"],
    ["add", 1125, 1300],
    ["merge", 1290, 1310],
]

# Making and removing tables. No graph, so this is quick.
TABLES = [["create", 0, 30], ["add", 30, 35], ["merge", 25, 40], ["optimize"], ["reopen"], ["restore", 0, 35],
          ["merge", 38, 41], ["clean"], ["replace", 32, 38], ["drop"], ["create", 100, 150], ["add", 200, 203]]
# Replacing them, with a segment and a log, just a log, or nothing there.
OVERWRITES = [
    ["overwrite", 0, 30], ["add", 30, 35], ["optimize"], ["delete", 2, 4], ["overwrite", 100, 150], ["add", 200, 203],
    ["overwrite", 300, 340], ["reopen"], ["overwrite", 400, 420], ["drop"], ["overwrite", 500, 507],
]
# Copy-on-write branches: created, written to, optimized and deleted while main goes on.
BRANCHES = [
    ["create", 0, 30], ["branch_create", "dev"], ["branch_add", 100, 120], ["branch_optimize"],
    ["add", 30, 35], ["branch_add", 120, 130], ["branch_delete", "dev"], ["reopen"],
    ["branch_create", "again"], ["branch_add", 200, 210], ["delete", 0, 5],
    ["branch_delete", "again"], ["optimize"], ["add", 35, 40],
]
SESSIONS = pytest.mark.parametrize(
    "package, steps",
    [(PYTHON, STEPS), (PYTHON, TABLES), (PYTHON, OVERWRITES), (PYTHON, BRANCHES),
     (NODE, STEPS), (NODE, TABLES), (NODE, OVERWRITES), (NODE, BRANCHES)],
    ids=["python-writes", "python-tables", "python-overwrites", "python-branches",
         "node-writes", "node-tables", "node-overwrites", "node-branches"],
)


@pytest.fixture(scope="session")
def preload(tmp_path_factory) -> Path:
    built = tmp_path_factory.mktemp("disk") / "disk.so"
    flags = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared"]
    subprocess.run(["cc", *flags, str(HERE / "disk.c"), "-o", str(built), "-ldl", "-lpthread"], check=True)
    return built


@pytest.fixture
def scratch():
    """A directory in memory where there is one: these tests flush thousands of times."""
    with tempfile.TemporaryDirectory(dir="/dev/shm" if os.path.isdir("/dev/shm") else None) as at:
        yield Path(at)


def run(package: list[str], preload: Path, root: Path, steps: list = STEPS, **settings) -> int:
    root.mkdir()
    env = os.environ | {"LD_PRELOAD": str(preload), "DISK_ROOT": str(root)}
    env |= {f"DISK_{k.upper()}": str(v) for k, v in settings.items()}
    done = subprocess.run([*package, str(root), json.dumps(steps)], env=env, capture_output=True, text=True)
    assert done.returncode in (0, -9), done.stderr
    return done.returncode


def notes_of(root: Path) -> str:
    return (root / "notes").read_text() if (root / "notes").exists() else ""


def _check(root: Path, notes: str, steps: list, name: str) -> list[str]:
    states, bad = allowed(steps, notes)
    bad = bad or check(root, states)
    shutil.rmtree(root)
    return [f"{name}: {b}" for b in bad]


def _lose_power(trace: Path, steps: list, cuts: list[int], scratch: Path, seeds: int, flushes: bool = True) -> list[str]:
    changes = [c for c in read_trace(trace) if flushes or c.op != "S"]
    disk, notes, bad = Disk(), "", []
    for at, change in enumerate(changes, 1):
        if change.op == "N":
            notes += change.data.decode()
            continue
        disk.change(change)
        for seed in range(seeds if at in cuts else 0):
            root = scratch / f"{at}-{seed}"
            root.mkdir()
            disk.lose_power(root, random.Random(at * 1000 + seed))
            bad += _check(root, notes, steps, f"power lost after change {at} ({change.op} {change.path}), seed {seed}")
    return bad


def spread(task, parts: list[tuple]) -> list[str]:
    """Runs `task` in other processes, so that a crash of the library is a failed test."""
    with ProcessPoolExecutor(os.cpu_count(), mp_context=multiprocessing.get_context("spawn")) as pool:
        return [b for found in [pool.submit(task, *p) for p in parts] for b in found.result()]


@SESSIONS
def test_a_power_loss_after_any_change_loses_nothing_that_was_promised(package, steps, preload, scratch):
    trace = scratch / "trace"
    run(package, preload, scratch / "whole", steps, trace=trace)
    changes = len(read_trace(trace))
    seeds = 6 if package is PYTHON else 2
    assert spread(_lose_power, [(trace, steps, list(range(k, changes + 1, 8)), scratch, seeds) for k in range(8)]) == []


def test_power_losses_are_harsh_enough_to_notice_missing_flushes(preload, scratch):
    trace = scratch / "trace"
    run(PYTHON, preload, scratch / "whole", TABLES, trace=trace)
    assert _lose_power(trace, TABLES, list(range(10, 60)), scratch, 1, flushes=False)


def test_dropping_a_table_keeps_others_out_until_its_files_are_gone(preload, scratch):
    """Else the drop could go on to remove files of a table that was created there meanwhile."""
    trace, disk, let_go = scratch / "trace", Disk(), 0
    run(PYTHON, preload, scratch / "whole", TABLES, trace=trace)
    for change in read_trace(trace):
        if change.op == "N":
            continue
        folder = change.path.removesuffix("/LOCK")
        if Path(folder).name == "t.artery" and change.op in "UR":
            assert [path for path in disk.now if path.startswith(folder + "/")] == [folder + "/LOCK"]
            let_go += 1
        disk.change(change)
    assert let_go == 1


def every(package) -> int:
    """How many changes to go on by. Python takes longer to start, and below the package both are the same."""
    return 4 if package is PYTHON else 1


def sweep(package, preload: Path, scratch: Path, steps: list, settings) -> tuple[list[str], Counter]:
    """Runs a session for each change, or each few, with `settings(change)`, and checks what each leaves."""
    trace = scratch / "trace"
    run(package, preload, scratch / "whole", steps, trace=trace)
    changes = sum(c.op != "N" for c in read_trace(trace))

    def one(at: int):
        root = scratch / str(at)
        run(package, preload, root, steps, **settings(at))
        return root, notes_of(root), steps, f"change {at}"

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        parts = list(pool.map(one, range(1, changes + 1, every(package))))
    words = Counter(line.split()[0] for _, notes, *_ in parts for line in notes.splitlines())
    return spread(_check, parts), words


@SESSIONS
def test_killing_the_process_in_any_change_loses_nothing_that_was_promised(package, steps, preload, scratch):
    bad, _ = sweep(package, preload, scratch, steps, lambda at: {"kill_at": at})
    assert bad == []


@SESSIONS
def test_a_disk_error_in_any_change_is_reported_and_loses_nothing(package, steps, preload, scratch):
    bad, words = sweep(package, preload, scratch, [*steps, ["heal"]], lambda at: {"fail_at": at})
    assert bad == [] and words["failed"] > 10


@PACKAGES
def test_a_disk_that_fills_up_is_reported_and_loses_nothing(package, preload, scratch):
    steps = [*STEPS, ["heal"], ["add", 2000, 2400], ["optimize"]]
    full = {"errno": errno.ENOSPC, "fail_for": 10**9}
    bad, words = sweep(package, preload, scratch, steps, lambda at: {"fail_at": at, **full})
    assert bad == [] and words["failed"] > 10


# Section kinds of docs/format.md that hold rows. The others are indexes, which a rebuild makes anew.
ROWS = {2: "vectors", 3: "vector side data", 8: "column data", 9: "column validity"}


def sections(segment: bytes) -> list[tuple[int, int, int]]:
    """(kind, offset, length) of each section."""
    count = struct.unpack_from("<I", segment, 12)[0]
    found = [struct.unpack_from("<IIQQ", segment, 64 + 40 * i) for i in range(count)]
    return [(kind, offset, size) for kind, _, offset, size in found if size]


def _damage(whole: Path, root: Path, name: str, content: bytes) -> str:
    """What opening and rebuilding a table makes of `content` in place of one of its files."""
    from arterydb import connect
    from arterydb.exceptions import ArteryError, CorruptError, StorageError, VersionError

    shutil.copytree(whole, root)
    (root / "t.artery" / name).write_bytes(content)
    told = "nothing"
    try:
        table = connect(root).open_table("t")
        told = "opened"
        try:
            check_all_reads(table)
        except ArteryError:
            pass  # An index may turn out to be unreadable.
        table.create_index(metric="cosine")
        told = "wrong rows" if answers(table, frozenset(range(1200)) - {3}) else "right"
        table.close()
    except (CorruptError, StorageError, VersionError):  # Storage: CURRENT may name a manifest that is not there.
        told = "refused to open" if told == "nothing" else "refused to rebuild"
    shutil.rmtree(root)
    return told


def _damage_all(whole: Path, scratch: Path, trials: list[tuple[str, bytes, set[str], str]]) -> list[str]:
    bad = []
    for at, (name, content, fine, what) in enumerate(trials):
        told = _damage(whole, scratch / f"{os.getpid()}-{at}", name, content)
        if told not in fine:
            bad.append(f"{what}: {told}")
    return bad


def test_damage_to_any_file_is_reported_before_it_spreads(preload, scratch):
    whole = scratch / "whole"
    # Ends in one large write, the hardest to tell from an unfinished one.
    run(PYTHON, preload, whole, [["create", 0, 1100], ["optimize"], ["clean"], ["delete", 3, 4], ["add", 1100, 1200]])
    files = {p.name: p.read_bytes() for p in (whole / "t.artery").iterdir()}
    rng = random.Random(1)

    def flipped(raw: bytes, first: int, size: int) -> bytes:
        out = bytearray(raw)
        out[first + rng.randrange(size)] ^= 1 << rng.randrange(8)
        return bytes(out)

    trials = []
    for name, raw in files.items():
        if name == "LOCK" or name.endswith(".end"):
            continue
        for _ in range(20):
            cut = rng.randrange(len(raw) - 24 if name.startswith("wal") else len(raw))
            trials.append((name, raw[:cut], {"refused to open"}, f"{name} cut to {cut} bytes"))
        if name.startswith("seg"):
            for kind, offset, size in sections(raw):
                # What damage there does to searches before a rebuild is not promised.
                fine = {"refused to open", "refused to rebuild"} | (set() if kind in ROWS else {"right"})
                trials += [(name, flipped(raw, offset, size), fine, f"section {kind} of {name}") for _ in range(5)]
        else:
            size = len(raw) - 24 if name.startswith("wal") else len(raw)
            trials += [(name, flipped(raw, 0, size), {"refused to open"}, name) for _ in range(40)]
    assert spread(_damage_all, [(whole, scratch, trials[k::8]) for k in range(8)]) == []


def _damage_old(whole: Path, root: Path, names: list[str]) -> list[str]:
    """What goes wrong when files that only old versions use are damaged."""
    from datetime import timedelta

    from arterydb import connect
    from arterydb.exceptions import ArteryError

    bad, now = [], frozenset(range(5, 60))
    for name in names:
        for cut in (False, True):
            shutil.copytree(whole, root)
            path = root / "t.artery" / name
            raw = bytearray(path.read_bytes())
            raw[len(raw) // 2] ^= 1
            path.write_bytes(raw[: len(raw) // 2] if cut else raw)
            table, told = connect(root).open_table("t"), 0
            if answers(table, now):
                bad.append(f"{name}: the newest version is wrong")
            for version in range(1, table.version):
                try:
                    table.checkout(version)
                    table.verify()
                    if answers(table, frozenset(table.to_arrow()["id"].to_pylist())):
                        bad.append(f"{name}: version {version} is wrong")
                except ArteryError:
                    told += 1
            table.checkout_latest()
            table.optimize(cleanup_older_than=timedelta(0))
            if told == 0 or answers(table, now) or len(table.list_versions()) != 1:
                bad.append(f"{name}: told {told} times, then {answers(table, now)}")
            table.close()
            shutil.rmtree(root)
    return bad


def test_damage_to_old_versions_is_reported_and_stays_there(preload, scratch):
    steps = [["create", 0, 30], ["optimize"], ["add", 30, 50], ["optimize"], ["delete", 0, 5], ["index", {}],
             ["add", 50, 60], ["optimize"]]
    run(PYTHON, preload, scratch / "whole", steps)
    run(PYTHON, preload, scratch / "clean", [*steps, ["clean"]])
    names = [{p.name for p in (scratch / at / "t.artery").iterdir()} for at in ("whole", "clean")]
    # What the newest version uses until the clean-up replaces it.
    newest = {(scratch / "whole/t.artery/CURRENT").read_text(), max(names[0] & {f"wal-{n}.log" for n in range(10)})}
    old = sorted(name for name in names[0] - names[1] - newest if not name.endswith(".end"))
    assert len(old) > 6
    assert spread(_damage_old, [(scratch / "whole", scratch / str(k), old[k::4]) for k in range(4)]) == []


def test_node_verify_finds_damage_that_searches_do_not(preload, scratch):
    whole = scratch / "whole"
    run(NODE, preload, whole, [["create", 0, 1100], ["optimize"]])
    segment = whole / "t.artery" / "seg-0.art"
    sound = segment.read_bytes()
    script = """
        import { connect } from "%s";
        const table = await (await connect(process.argv[1])).openTable("t");
        await table.search(new Array(8).fill(0.1)).toArray();
        console.log(await table.verify().then(() => "sound", (e) => e.kind));
    """ % (HERE.parents[1] / "bindings/node/dist/index.js")

    def verify() -> str:
        done = subprocess.run(["node", "--input-type=module", "-e", script, str(whole)], capture_output=True, text=True)
        return done.stdout.strip() or done.stderr

    assert verify() == "sound"
    for kind in ROWS.keys() | {4, 6}:
        for found, offset, size in sections(sound):
            if found == kind:
                bad = bytearray(sound)
                bad[offset + size // 2] ^= 1
                segment.write_bytes(bad)
                assert verify() == "Corrupt", f"section {kind}"
