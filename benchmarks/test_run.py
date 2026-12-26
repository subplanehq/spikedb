"""The benchmark itself still runs, small enough for tools/check.sh. Its numbers mean nothing at this size."""

import json
import subprocess
import sys
from pathlib import Path


def test_a_small_run_reports_every_measurement(tmp_path):
    out = tmp_path / "small"
    sizes = ["--data", "synthetic", "--rows", "2000", "--dim", "32", "--queries", "50", "--cold-runs", "1"]
    command = [sys.executable, str(Path(__file__).with_name("run.py")), *sizes, "--engines", "arterydb"]
    subprocess.run([*command, "--work", str(tmp_path / "work"), "--out", str(out)], check=True)
    [result] = json.loads(out.with_suffix(".json").read_text())["results"]
    assert "error" not in result
    assert result["queries"]["vector"]["recall"] >= 0.95
    assert result["queries"]["filtered"]["recall"] >= 0.95
    assert "against the README's targets" in out.with_suffix(".md").read_text()


def test_a_built_table_keeps_only_the_files_of_its_last_version(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent))
    import data as datasets
    from engines import ArteryDB

    data = datasets.load(tmp_path, "synthetic", 2000, 32, 10, 5, 1)
    path = tmp_path / "build"
    ArteryDB().build(path, data)
    files = {p.name: p.stat().st_size for p in (path / "bench.artery").iterdir() if p.is_file()}
    assert len([name for name in files if name.startswith("MANIFEST-")]) == 1
    assert len([name for name in files if name.startswith("seg-")]) == 1
    seg = sum(size for name, size in files.items() if name.startswith("seg-"))
    assert sum(files.values()) - seg < 4096
