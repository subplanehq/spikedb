#!/usr/bin/env python3
"""Tests ArteryDB on this computer, for the platforms nobody has a machine for in the cloud:

    python3 tools/platform_check.py

Builds the library, then runs the engine's tests, the Python and Node packages' tests, and checks of what
differs between systems: locks, a killed writer, paths, and tables that another platform wrote. Everything
is installed under ~/.blood and target/. The summary is printed and kept in target/platform-check.txt.
Needs git, Clang 16 or newer and Python 3.10 or newer; Node 22.18 or newer adds the Node package.
"""
import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
LIBRARY = {"darwin": "libarterydb.dylib", "win32": "arterydb.dll"}.get(sys.platform, "libarterydb.so")
# Kept beside the version and sums of tools/install-blood.sh, which has no Windows.
BLOOD = "0.0.22"
BLOOD_WINDOWS_SHA256 = "52292dd17861f8f33edab7b8f395e52487d184c5da01c6e2392d2cb2132cfbff"
WINDOWS_SETUP = """Install what is missing, open a new terminal and run this again:
  winget install LLVM.LLVM
  winget install Microsoft.VisualStudio.2022.BuildTools --override "--passive --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
and add C:\\Program Files\\LLVM\\bin to PATH."""


# The checks. They run in a process of their own, with the package and its dependencies importable.


def rows(start, end):
    return [{"id": i, "vector": [float(i * k % 101) for k in range(1, 17)], "text": f"word{i % 9}"} for i in range(start, end)]


def write_forever(directory):
    """Adds rows until killed, printing how many are acknowledged."""
    import arterydb

    table = arterydb.connect(directory).open_table("t")
    done = table.count_rows()
    while True:
        table.add(rows(done, done + 20))
        done += 20
        print(done, flush=True)
        if done % 400 == 0:
            table.optimize()


def child(*args):
    command = [sys.executable, str(Path(__file__).resolve()), *args]
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def fresh(directory, count=1100):
    import arterydb

    table = arterydb.connect(directory).create_table("t", data=rows(0, count))
    table.optimize()
    return table


def use(directory):
    fresh(directory).close()
    import arterydb

    table = arterydb.connect(directory).open_table("t")
    assert table.count_rows() == 1100
    assert table.search(rows(7, 8)[0]["vector"]).limit(1).to_list()[0]["id"] == 7
    table.close()


def check_lock(base):
    directory = str(base / "lock")
    table = fresh(directory)
    writer = child("--write", directory)
    if WINDOWS:
        _, error = writer.communicate(timeout=120)
        assert "LockedError" in error, f"a second process was not refused: {error[-500:]}"
        table.close()
        return
    for number in range(20):
        table.add(rows(-20 * number - 20, -20 * number))
        acknowledged = int(writer.stdout.readline())
    assert table.count_rows("id >= 0") >= acknowledged - 400, "writes of a second process are missing"
    writer.kill()
    writer.wait()
    assert table.count_rows("id < 0") == 400, "writes were lost to a second process"
    table.close()


def check_kill(base):
    directory = str(base / "kill")
    fresh(directory).close()
    import arterydb

    for wait in (0.5, 1.0, 1.7, 2.3):
        writer = child("--write", directory)
        acknowledged = int(writer.stdout.readline())
        end = time.time() + wait
        while time.time() < end:
            acknowledged = int(writer.stdout.readline())
        writer.kill()
        # What it printed before it died was acknowledged too.
        for line in writer.stdout:
            if line.endswith("\n"):
                acknowledged = int(line)
        writer.wait()
        table = arterydb.connect(directory).open_table("t")
        found = table.count_rows()
        table.close()
        assert found >= acknowledged, f"{acknowledged} rows were acknowledged, {found} are there"


def check_drop(base):
    import arterydb

    db = arterydb.connect(base / "drop")
    for count in (1100, 1300):
        table = db.create_table("t", data=rows(0, count))
        table.optimize()
        table.delete("id < 10")
        table.optimize()
        assert table.count_rows() == count - 10
        db.drop_table("t")
        assert db.table_names() == []


def check_unicode_path(base):
    use(str(base / "données 東京 \U0001f600"))


def check_long_path(base):
    use(str(base.joinpath(*["d" * 60] * 6)))


def check_relative_path(base):
    os.chdir(base)
    use("relative/db")
    os.chdir(ROOT)


def check_speed(base):
    import arterydb
    import numpy as np
    import pyarrow as pa

    vectors = np.random.default_rng(1).normal(size=(20_000, 768)).astype("f4")
    column = pa.FixedSizeListArray.from_arrays(pa.array(vectors.reshape(-1)), 768)
    start = time.perf_counter()
    table = arterydb.connect(base / "speed").create_table("t", data=pa.table({"id": range(20_000), "vector": column}))
    table.optimize()
    built = time.perf_counter() - start
    times = []
    for query in vectors[:300]:
        start = time.perf_counter()
        table.search(query).limit(10).to_arrow()
        times.append((time.perf_counter() - start) * 1000)
    table.close()
    times.sort()
    return f"20,000 x 768 indexed in {built:.1f} s, search median {times[150]:.2f} ms, p99 {times[297]:.2f} ms"


CHECKS = {
    "another process writing too": check_lock,
    "killed while writing": check_kill,
    "dropped and made again": check_drop,
    "path with accents and emoji": check_unicode_path,
    "path over 260 characters": check_long_path,
    "relative path": check_relative_path,
    "speed": check_speed,
}


def run_checks():
    """Runs every check, and exits with 1 if one failed."""
    failed = False
    base = Path(tempfile.mkdtemp(prefix="arterydb-"))
    for name, check in CHECKS.items():
        try:
            print(f"PASS {name}: {check(base) or 'ok'}", flush=True)
        except Exception as error:  # Every kind of failure belongs in the report.
            failed = True
            print(f"FAIL {name}: {type(error).__name__}: {error}", flush=True)
    shutil.rmtree(base, ignore_errors=True)
    sys.exit(failed)


# Building, and running everything.


class Report:
    def __init__(self):
        self.lines = []

    def add(self, line):
        print(line, flush=True)
        self.lines.append(line)

    def step(self, name, command, cwd=ROOT, env=None, keep=1):
        """Runs a command and records whether it passed, with the last `keep` lines it printed."""
        print(f"... {name}", flush=True)
        start = time.time()
        try:
            done = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            code, output = done.returncode, done.stdout.decode("utf-8", "replace").strip().splitlines()
        except OSError as error:
            code, output = 1, [str(error)]
        self.add(f"{'FAIL' if code else 'PASS'} {name} ({time.time() - start:.0f} s)")
        for line in output[-40 if code else -keep:]:
            self.add(f"     {line}")
        return code == 0


def processor():
    if sys.platform == "darwin":
        return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
    return platform.processor() or "unknown processor"


def install_blood(report):
    """The compiler's path, or None."""
    if not WINDOWS:
        ok = report.step("install Blood", ["sh", str(ROOT / "tools/install-blood.sh")])
        return Path.home() / ".blood/bin/blood" if ok else None
    home = Path.home() / f".blood/toolchains/v{BLOOD}"
    blood = home / "bin/blood.exe"
    if not blood.exists():
        name = f"blood-{BLOOD}-windows-x86_64.zip"
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / name
            urllib.request.urlretrieve(f"https://github.com/anomalyco/blood/releases/download/v{BLOOD}/{name}", archive)
            if hashlib.sha256(archive.read_bytes()).hexdigest() != BLOOD_WINDOWS_SHA256:
                report.add("FAIL install Blood: checksum mismatch")
                return None
            with zipfile.ZipFile(archive) as files:
                files.extractall(home)
    return blood if report.step("install Blood", [str(blood), "--version"]) else None


def make_python(report):
    """A Python with what the package needs, apart from the one that runs this, or None."""
    home = ROOT / "target/platform-venv"
    python = home / ("Scripts/python.exe" if WINDOWS else "bin/python")
    if not python.exists() and not report.step("make a Python environment", [sys.executable, "-m", "venv", str(home)]):
        return None
    wanted = ["pyarrow", "numpy", "pandas", "pydantic", "pytest"]
    ok = report.step("install Python packages", [str(python), "-m", "pip", "install", "-q", "--disable-pip-version-check", *wanted])
    return python if ok else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checks", action="store_true", help="run only the checks, with a library already built")
    parser.add_argument("--write", metavar="DIR", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.write:
        return write_forever(args.write)
    if args.checks:
        return run_checks()

    if sys.version_info < (3, 10):
        sys.exit(f"Python 3.10 or newer is needed, and this is {platform.python_version()}")
    if not shutil.which("clang"):
        sys.exit("Clang is missing.\n" + (WINDOWS_SETUP if WINDOWS else "On a Mac, run: xcode-select --install"))

    report = Report()
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    report.add(f"ArteryDB {commit} on {platform.platform()} {platform.machine()}, {processor()}, Python {platform.python_version()}")
    (ROOT / "target").mkdir(exist_ok=True)
    blood = install_blood(report)
    library = ROOT / "target" / LIBRARY
    built = False
    if blood:
        report.step("fetch dependencies", [str(blood), "pkg", "fetch"])
        built = report.step("build the library", [str(blood), "build", "artery.capi", "--emit", "cdylib", "-o", str(library)])
        report.step("engine tests", [str(blood), "test", "--release"])
    if built:
        env = {**os.environ, "ARTERYDB_LIBRARY": str(library), "PYTHONPATH": str(ROOT / "bindings/python"), "PYTHONUTF8": "1"}
        python = make_python(report)
        if python:
            report.step("Python package tests", [str(python), "-m", "pytest", "-q", "bindings/python"], env=env)
            report.step("platform checks", [str(python), str(Path(__file__).resolve()), "--checks"], env=env, keep=len(CHECKS))
        npm, node = shutil.which("npm"), shutil.which("node")
        if npm and node:
            package = ROOT / "bindings/node"
            if report.step("Node package build", [npm, "ci"], cwd=package) and report.step("Node addon", [npm, "run", "build"], cwd=package):
                report.step("Node package tests", [npm, "test"], cwd=package, keep=9)
        else:
            report.add("SKIP Node package: Node is not installed")
    failed = sum(line.startswith("FAIL") for line in report.lines)
    report.add(f"{failed} steps failed" if failed or not built else "Everything passed")
    kept = ROOT / "target/platform-check.txt"
    kept.write_text("\n".join(report.lines) + "\n", encoding="utf-8")
    print(f"\nSend back the lines above, or the file {kept}")
    sys.exit(1 if failed or not built else 0)


if __name__ == "__main__":
    main()
