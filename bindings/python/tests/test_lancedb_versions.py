"""Versions, going back, tags and cleaning up, run against LanceDB itself and against ArteryDB."""

import datetime
import importlib
import random
import threading

import pyarrow as pa
import pytest

NOW = datetime.timedelta(0)
ERRORS = (ValueError, RuntimeError)


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture
def db(module, tmp_path):
    return module.connect(tmp_path / "db")


def ids(table):
    return sorted(table.to_arrow()["id"].to_pylist())


def rows(*numbers):
    return [{"id": n, "text": f"row {n}", "vector": [float(n), 1.0]} for n in numbers]


def files(tmp_path):
    return sum(f.stat().st_size for f in (tmp_path / "db").rglob("*") if f.is_file())


def test_every_write_makes_a_version(db):
    table = db.create_table("t", rows(1, 2))
    assert table.version == 1
    assert table.add(rows(3)).version == 2
    assert table.delete("id = 1").version == 3
    assert table.update(where="id = 2", values={"text": "new"}).version == 4
    assert table.update(where="id = 99", values={"text": "new"}).version == 4
    merge = table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all()
    assert merge.execute(rows(2, 4)).version == 5
    assert table.add_columns({"more": "id + 1"}).version == 6
    assert table.alter_columns({"path": "more", "rename": "less"}).version == 7
    assert table.drop_columns(["less"]).version == 8
    assert table.version == 8 and db.open_table("t").version == 8
    listed = table.list_versions()
    assert [v["version"] for v in listed] == list(range(1, 9))
    times = [v["timestamp"] for v in listed]
    assert times == sorted(times) and datetime.datetime.now() - times[0] < datetime.timedelta(minutes=5)


def test_looking_at_an_old_version(db):
    table = db.create_table("t", rows(1, 2))
    table.add(rows(3))
    table.delete("id = 1")
    other = db.open_table("t")
    for version, held in [(1, [1, 2]), (2, [1, 2, 3]), (3, [2, 3])]:
        table.checkout(version)
        assert ids(table) == held and table.version == version and table.count_rows() == len(held)
        assert ids(other) == [2, 3]
    table.checkout(1)
    assert [r["id"] for r in table.search([1.0, 1.0]).limit(1).to_list()] == [1]
    for write in [
        lambda: table.add(rows(9)),
        lambda: table.delete("id = 2"),
        lambda: table.update(values={"text": "x"}),
        lambda: table.merge_insert("id").when_matched_update_all().execute(rows(2)),
        lambda: table.add_columns({"a": "1"}),
        lambda: table.drop_columns(["text"]),
        lambda: table.optimize(),
        lambda: table.create_scalar_index("id"),
        lambda: table.add(rows(9), mode="overwrite"),
    ]:
        with pytest.raises(ERRORS, match="cannot be modified when a specific version is checked out"):
            write()
    assert ids(table) == [1, 2]
    table.checkout_latest()
    assert ids(table) == [2, 3]
    table.add(rows(4))
    assert table.version == 4


@pytest.mark.parametrize("version", [0, 4, 1000, "nope"])
def test_versions_that_are_not_there(db, version):
    table = db.create_table("t", rows(1))
    table.add(rows(2))
    table.add(rows(3))
    for go in [table.checkout, table.restore]:
        with pytest.raises(ValueError, match="no longer exists. Was it cleaned up"):
            go(version)
    with pytest.raises(ERRORS):
        table.restore()
    assert ids(table) == [1, 2, 3] and table.version == 3


def test_going_back_for_good(db):
    table = db.create_table("t", rows(1, 2))
    table.add(rows(3))
    table.drop_columns(["text"])
    table.restore(2)
    assert table.version == 4 and ids(table) == [1, 2, 3] and "text" in table.schema.names
    assert table.add(rows(5)).version == 5
    table.checkout(1)
    table.restore()
    assert table.version == 6 and ids(table) == [1, 2]
    table.add(rows(7))
    table.checkout(3)
    assert "text" not in table.schema.names


def test_undoing_an_overwrite(db):
    table = db.create_table("t", rows(1, 2))
    table.optimize()
    table.add([{"id": 5, "text": "only", "vector": [0.0, 0.0]}], mode="overwrite")
    new = db.create_table("t", [{"b": 1}], mode="overwrite")
    assert new.schema.names == ["b"]
    new.restore(1)
    assert ids(new) == [1, 2] and new.schema.names == ["id", "text", "vector"]


def test_indexes_come_back_too(db):
    table = db.create_table("t", [{"id": i, "text": f"word{i % 10} common", "vector": [float(i), 0.0]} for i in range(600)])
    table.create_fts_index("text")
    before = table.version
    table.delete("id >= 100")
    table.optimize()
    assert len(table.search("word7", query_type="fts").limit(100).to_list()) == 10
    table.checkout(before)
    assert len(table.search("word7", query_type="fts").limit(100).to_list()) == 60
    assert [r["id"] for r in table.search([500.2, 0.0]).limit(2).to_list()] == [500, 501]
    table.restore()
    assert len(table.search("word7", query_type="fts").where("id > 500").limit(100).to_list()) == 10


def test_tags(db):
    table = db.create_table("t", rows(1))
    table.add(rows(2))
    table.add(rows(3))
    table.tags.create("first", 1)
    table.tags.create("two.0_a-b", 2)
    table.tags.create("now")
    assert {name: tag["version"] for name, tag in table.tags.list().items()} == {"first": 1, "two.0_a-b": 2, "now": 3}
    assert table.tags.get_version("two.0_a-b") == 2 and table.version == 3
    table.checkout("first")
    assert ids(table) == [1]
    table.tags.create("here")
    assert table.tags.get_version("here") == 1
    table.checkout_latest()
    table.tags.update("first", 2)
    table.restore("first")
    assert ids(table) == [1, 2] and table.version == 4
    table.tags.delete("first")
    for wrong in [
        lambda: table.tags.create("now", 1),
        lambda: table.tags.create("later", 99),
        lambda: table.tags.create("a b", 1),
        lambda: table.tags.create("", 1),
        lambda: table.tags.create("..", 1),
        lambda: table.tags.create("a/b", 1),
        lambda: table.tags.update("nope", 1),
        lambda: table.tags.update("now", 99),
        lambda: table.tags.delete("nope"),
        lambda: table.tags.get_version("nope"),
        lambda: table.checkout("first"),
    ]:
        with pytest.raises(ERRORS):
            wrong()
    assert sorted(table.tags.list()) == ["here", "now", "two.0_a-b"]


def test_cleaning_up(module, db, tmp_path):
    big = pa.table({"id": range(20_000), "text": ["x" * 50] * 20_000})
    table = db.create_table("t", big)
    table.add(big)
    table.tags.create("kept", 1)
    table.delete("id >= 10")
    table.optimize()
    whole = files(tmp_path)
    assert table.cleanup_old_versions(datetime.timedelta(days=1)).old_versions == 0
    table.checkout(2)
    assert table.count_rows() == 40_000
    table.checkout_latest()
    before = table.version
    if module.__name__ == "arterydb":
        done = table.cleanup_old_versions(NOW)
        assert done.old_versions == before - 2 and done.bytes_removed > 0
    else:  # where this call fails if there is a tag
        table.optimize(cleanup_older_than=NOW)
    assert [v["version"] for v in table.list_versions()] == [1, before]
    table.checkout("kept")
    assert table.count_rows() == 20_000
    table.checkout_latest()
    with pytest.raises(ValueError, match="Was it cleaned up"):
        table.checkout(2)
    table.tags.delete("kept")
    table.optimize(cleanup_older_than=NOW)
    assert files(tmp_path) < whole / 20
    assert table.count_rows() == 20 and len(table.list_versions()) == 1
    table.add(big.slice(0, 5))
    assert table.version > before


def test_optimize_keeps_what_is_recent(db):
    table = db.create_table("t", rows(1))
    for n in range(2, 6):
        table.add(rows(n))
        table.optimize()
    for v in table.list_versions():
        table.checkout(v["version"])
        assert ids(table)[0] == 1
    table.checkout(1)
    assert ids(table) == [1]


def test_random_histories_are_the_same_in_both(tmp_path):
    """The same writes to both, after which every version has to hold what LanceDB's has."""
    pytest.importorskip("lancedb")
    for seed in range(6):
        rng = random.Random(seed)
        tables = [
            importlib.import_module(name).connect(tmp_path / f"{name}{seed}").create_table("t", rows(*range(5)))
            for name in ("lancedb", "arterydb")
        ]
        contents = [[list(range(5))], [list(range(5))]]
        at, new = 5, 0
        for _ in range(25):
            act = rng.choice(["add", "add", "delete", "update", "optimize", "restore", "column", "merge"])
            pick = rng.randrange(1 << 30)
            new += 1
            back = contents[0][pick % len(contents[0])]
            for side, table in enumerate(tables):
                if act == "add":
                    table.add(pa.Table.from_pylist(rows(at, at + 1), schema=pa.schema([f for f in table.schema if f.name in ("id", "text", "vector")])))
                elif act == "delete":
                    table.delete(f"id % 7 = {pick % 7}")
                elif act == "update":
                    table.update(where=f"id % 5 = {pick % 5}", values={"id": 100 + pick % 50})
                elif act == "optimize":
                    table.optimize()
                elif act == "restore":
                    # Versions are not numbered alike, since optimize and deletes of nothing differ.
                    old = reversed([v["version"] for v in table.list_versions()])
                    table.restore(next(v for v in old if see(table, v) == back))
                elif act == "column":
                    table.add_columns({f"c{new}": "id * 2"})
                elif act == "merge":
                    wanted = pa.table({"id": [at, 0], "text": ["m", "n"], "vector": pa.array([[1.0, 1.0]] * 2, pa.list_(pa.float32(), 2))})
                    if len(set(ids(table))) == len(ids(table)):
                        table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(wanted)
                contents[side].append(ids(table))
            at += 2
            assert contents[0][-1] == contents[1][-1], (seed, act)
        seen = []
        for table in tables:
            history = [see(table, v["version"]) for v in table.list_versions()]
            seen.append([h for i, h in enumerate(history) if i == 0 or h != history[i - 1]])
        assert seen[0] == seen[1]


def see(table, version):
    table.checkout(version)
    try:
        return ids(table)
    finally:
        table.checkout_latest()


def test_others_read_old_versions_while_they_are_cleaned_up(tmp_path):
    """Whoever opens a version gets its rows or is told that it is gone, whatever happens meanwhile."""
    import arterydb

    table = arterydb.connect(tmp_path / "db").create_table("t", rows(0))
    failed, stop = [], threading.Event()

    def read():
        mine = arterydb.connect(tmp_path / "db").open_table("t")
        try:
            while not stop.is_set():
                for v in mine.list_versions()[-3:]:
                    try:
                        mine.checkout(v["version"])
                        assert mine.count_rows("id < 1000000") == mine.count_rows() > 0
                    except ValueError as e:
                        assert "cleaned up" in str(e), e
        except BaseException as e:
            failed.append(e)

    threads = [threading.Thread(target=read) for _ in range(3)]
    for t in threads:
        t.start()
    for n in range(1, 150):
        table.add(rows(n))
        if n % 5 == 0:
            table.optimize()
        if n % 7 == 0:
            table.cleanup_old_versions(NOW)
        if n % 31 == 0:
            table.restore(table.version)
    stop.set()
    for t in threads:
        t.join()
    assert not failed, failed
    assert table.count_rows() == 150
