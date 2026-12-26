"""Whether what a session left behind is something its caller was promised."""

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "bindings/python"))

import arterydb
from arterydb.exceptions import NotFoundError
from session import rows, vector

# The ids in the table, or None for no table.
State = frozenset | None


def after(state: State, step: list) -> State:
    what, *arguments = step
    if what in ("create", "overwrite") or (what == "replace" and state is not None):
        return frozenset(range(*arguments))
    if what == "drop" or state is None:
        return None
    if what == "restore":
        return frozenset(range(*arguments))
    if what in ("add", "merge"):
        return state | frozenset(range(*arguments))
    if what == "delete":
        return state - frozenset(range(*arguments))
    # Branch operations never change main's rows.
    return state


def allowed(steps: list, notes: str) -> tuple[set[State], list[str]]:
    """The states a session with these notes may leave, and what it saw go wrong itself."""
    settled: set[State] = {None}
    possible, bad = settled, []
    for line in notes.splitlines():
        word, _, rest = line.partition(" ")
        if word == "begin":
            step = steps[int(rest)]
            possible = settled | {after(s, step) for s in settled}
        elif word == "done":
            possible = settled = {after(s, step) for s in settled}
        elif word == "failed":
            possible = settled
        elif word == "unknown":
            settled = possible
        elif word == "rows":
            possible = settled = {s for s in settled if s is not None and len(s) == int(rest)}
            if not settled:
                return {None}, [f"{rest} rows after step {step}"]
        elif word != "heal":
            bad.append(line)
    return possible, bad


def answers(table, ids: frozenset) -> list[str]:
    """What is wrong with a table that should hold `ids`: every value, and every kind of search."""
    bad = []
    order = sorted(ids)
    if table.count_rows() != len(order):
        bad.append(f"counts {table.count_rows()} rows, not {len(order)}")
    found, want = table.to_arrow().sort_by("id"), rows_of(order)
    exact = ["id", "tag", "text", "score", "even"]
    if found.select(exact).to_pydict() != want.select(exact).to_pydict() or not near_enough(found, want):
        bad.append(f"returns the wrong rows: {found.num_rows} for {len(order)}")
    for i in order[:: max(1, len(order) // 6)] + order[-1:]:
        near = table.search(vector(i)).limit(3).to_arrow()
        if near["id"][0].as_py() != i or not set(near["id"].to_pylist()) <= ids:
            bad.append(f"searching for the vector of {i} finds {near['id'].to_pylist()}")
        text = table.search(f"word{i}", query_type="fts").to_arrow()["id"].to_pylist()
        if text != [i]:
            bad.append(f"searching for the text of {i} finds {text}")
        if table.count_rows(f"score = {i / 4}") != 1:
            bad.append(f"filtering for {i} finds {table.count_rows(f'score = {i / 4}')} rows")
    return bad


def check_all_reads(table) -> None:
    """Reads by every index there is, whatever the answers are."""
    table.to_arrow()
    table.count_rows("tag = 'red' and score > 10 and even")
    for i in (0, 500, 1100):
        table.search(vector(i)).limit(10).to_arrow()
        table.search(vector(i)).where("tag = 'red'").limit(10).to_arrow()
        table.search(f"word{i} common", query_type="fts").to_arrow()


def check_versions(table) -> list[str]:
    """Reads every version there is. All rows there ever were have the values that their ids say."""
    old, bad = table._db.open_table("t"), []
    versions = [v["version"] for v in table.list_versions()]
    if versions != list(range(versions[0], table.version + 1)):
        bad.append(f"has versions {versions}, and is at {table.version}")
    for version in versions:
        old.checkout(version)
        old.verify()
        ids = frozenset(map(int, old.to_arrow()["id"].to_pylist()))  # Node stores them as floats
        if len(ids) != old.count_rows():
            bad.append(f"version {version} counts {old.count_rows()} rows and has {len(ids)}")
        if (version - table.version) % 3 == 1:  # Some, as this takes most of the time.
            bad += [f"version {version}: {b}" for b in answers(old, ids)]
    old.checkout_latest()
    return bad


def near_enough(found, want) -> bool:
    """Whether the vectors agree to within what storing them in 8 bits an element loses."""
    pairs = zip(found["vector"].combine_chunks().values.to_pylist(), want["vector"].combine_chunks().values.to_pylist())
    return all(abs(a - b) < 0.003 for a, b in pairs)


def rows_of(ids: list[int]):
    whole = rows(0, ids[-1] + 1) if ids else rows(0, 0)
    return whole.take(ids)


def check(root: Path, states: set[State], use: bool = True) -> list[str]:
    """Opens what is under `root` and answers what is wrong. With `use`, also goes on writing to it."""
    try:
        db = arterydb.connect(root)
        try:
            table = db.open_table("t")
        except NotFoundError:
            if None not in states:
                return ["the table is gone"]
            if not use:
                return []
            table, now = db.create_table("t", rows(0, 40)), frozenset(range(40))
        else:
            count = table.count_rows()
            now = next((s for s in states if s is not None and len(s) == count), None)
            if now is None:
                return [f"{count} rows, allowed {[s if s is None else len(s) for s in states]}"]
        # A branch that survived a crash must be readable and pass its own checks.
        try:
            branch_names = list(table.branches.list())
        except Exception as e:  # noqa: BLE001
            return [f"listing branches: {type(e).__name__}: {e}"]
        for name in branch_names:
            try:
                branch = table.branches.checkout(name)
                branch.verify()
                branch.to_arrow()
                branch.close()
            except Exception as e:  # noqa: BLE001
                return [f"branch {name}: {type(e).__name__}: {e}"]
        bad = answers(table, now)
        if use and not bad:
            now |= frozenset(range(5000, 5010))
            table.add(rows(5000, 5010))
            table.optimize()
            table.close()
            table = db.open_table("t")
            bad = [f"after going on: {b}" for b in answers(table, now)]
            bad += check_versions(table)
            table.optimize(cleanup_older_than=timedelta(0))
            bad += [f"after cleaning up: {b}" for b in answers(table, now)]
            for name in list(table.branches.list()):
                table.branches.delete(name)
            files = sorted(p.name.rstrip("0123456789") for p in (root / "t.artery").iterdir() if p.suffix not in (".art", ".end"))
            kinds = [f.split("-")[0] for f in files]
            allowed = [["CURRENT", "LOCK", "MANIFEST", "wal"], ["COUNTERS", "CURRENT", "LOCK", "MANIFEST", "wal"]]
            if kinds not in allowed:
                bad.append(f"files left over: {files}")
        table.close()
        return bad
    except Exception as e:  # noqa: BLE001 - whatever it is, it is the finding
        return [f"{type(e).__name__}: {e}"]
