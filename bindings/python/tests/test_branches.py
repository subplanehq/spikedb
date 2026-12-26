"""Copy-on-write table branches, run against LanceDB itself and against ArteryDB."""

import asyncio
import datetime
import importlib

import pyarrow as pa
import pytest

ERRORS = (ValueError, RuntimeError)
NOW = datetime.timedelta(0)


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture
def db(module, tmp_path):
    return module.connect(tmp_path / "db")


def rows(*numbers):
    return [{"id": n, "text": f"row {n}", "vector": [float(n), 1.0]} for n in numbers]


def ids(table):
    return sorted(table.to_arrow()["id"].to_pylist())


def test_current_branch_list_and_isolation(db):
    table = db.create_table("t", rows(1, 2, 3))
    assert table.current_branch() is None
    assert table.branches.list() == {}

    dev = table.branches.create("dev")
    assert dev.current_branch() == "dev"
    assert table.current_branch() is None
    assert dev.version == table.version == 1
    assert ids(dev) == [1, 2, 3]
    meta = table.branches.list()
    assert list(meta) == ["dev"]
    assert meta["dev"]["parent_branch"] is None
    assert meta["dev"]["parent_version"] == 1
    assert meta["dev"]["manifest_size"] > 0
    assert set(meta["dev"]) == {"parent_branch", "parent_version", "manifest_size"}

    dev.add(rows(4))
    assert ids(dev) == [1, 2, 3, 4]
    assert ids(table) == [1, 2, 3]
    assert dev.version == 2 and table.version == 1

    sibling = table.branches.create("sib")
    sibling.add(rows(9))
    assert ids(sibling) == [1, 2, 3, 9]
    assert ids(dev) == [1, 2, 3, 4]
    table.add(rows(5))
    assert ids(table) == [1, 2, 3, 5]
    assert ids(dev) == [1, 2, 3, 4]
    assert ids(sibling) == [1, 2, 3, 9]


def test_create_from_ref_version_tag_and_branch(db):
    table = db.create_table("t", rows(1, 2))
    table.add(rows(3))
    assert table.version == 2

    first = table.branches.create("first", from_version=1)
    assert first.version == 1 and ids(first) == [1, 2]
    assert table.branches.list()["first"]["parent_version"] == 1

    latest = table.branches.create("latest", from_ref="main")
    assert latest.version == 2 and ids(latest) == [1, 2, 3]
    assert latest.current_branch() == "latest"
    assert table.branches.list()["latest"]["parent_version"] == 2

    latest.add(rows(4))
    child = table.branches.create("child", from_ref="latest")
    assert child.version == latest.version == 3
    assert ids(child) == [1, 2, 3, 4]
    meta = table.branches.list()["child"]
    assert meta["parent_branch"] == "latest"
    assert meta["parent_version"] == 3

    table.tags.create("base", 1)
    tagged = table.branches.create("tagged", from_tag="base")
    assert tagged.version == 1 and ids(tagged) == [1, 2]
    meta = table.branches.list()["tagged"]
    assert meta["parent_branch"] is None and meta["parent_version"] == 1

    for kwargs in (
        {"from_tag": "base", "from_ref": "main"},
        {"from_tag": "base", "from_version": 1},
        {"from_tag": "base", "from_ref": "latest", "from_version": 1},
    ):
        with pytest.raises(ValueError, match="from_tag cannot be combined with"):
            table.branches.create("bad", **kwargs)
    with pytest.raises(ERRORS):
        table.branches.create("missing-tag", from_tag="nope")
    with pytest.raises(ERRORS):
        table.branches.create("missing-version", from_version=99)
    with pytest.raises(ERRORS):
        table.branches.create("missing-branch", from_ref="nope")


def test_duplicate_main_and_checkout_errors(db):
    table = db.create_table("t", rows(1, 2))
    dev = table.branches.create("dev")
    for name in ("main", "dev"):
        with pytest.raises(ERRORS):
            table.branches.create(name)
    for name in ("main",):
        with pytest.raises(ERRORS):
            table.branches.delete(name)
    wrongs = [
        lambda: table.branches.create("bad name"),
        lambda: table.branches.create(".."),
        lambda: table.branches.create(""),
        lambda: table.branches.checkout("nope"),
        lambda: table.branches.checkout("dev", 99),
        lambda: table.branches.delete("nope"),
    ]
    for wrong in wrongs:
        with pytest.raises(ERRORS):
            wrong()
    # ArteryDB also refuses path separators and Windows device names everywhere.
    from arterydb.exceptions import InvalidInputError
    import arterydb
    db2 = arterydb.connect(db.uri if hasattr(db, "uri") else str(db))
    t2 = db2.create_table("t2", rows(1))
    for name in ("a/b", "a\b", "CON", "com1.txt", "lpt9"):
        with pytest.raises(InvalidInputError):
            t2.branches.create(name)
    assert dev.current_branch() == "dev"


def test_pinned_checkout_is_read_only_and_main_checkout(db):
    table = db.create_table("t", rows(1, 2, 3))
    dev = table.branches.create("dev")
    dev.add(rows(4))
    pinned = table.branches.checkout("dev", 1)
    assert pinned.current_branch() == "dev"
    assert pinned.version == 1
    assert ids(pinned) == [1, 2, 3]
    refused = "cannot be modified when a specific version is checked out"
    for write in (
        lambda: pinned.add(rows(9)),
        lambda: pinned.delete("id = 2"),
        lambda: pinned.optimize(),
    ):
        with pytest.raises(ERRORS, match=refused):
            write()
    newer = table.branches.checkout("dev", 2)
    assert newer.version == 2 and ids(newer) == [1, 2, 3, 4]

    main = table.branches.checkout("main")
    assert main.current_branch() is None
    assert main.version == table.version and ids(main) == [1, 2, 3]
    main.add(rows(5))
    assert ids(main) == [1, 2, 3, 5]
    assert ids(dev) == [1, 2, 3, 4]


def test_delete_branch_and_parent_reference_protection(db):
    table = db.create_table("t", rows(1, 2))
    dev = table.branches.create("dev")
    child = table.branches.create("child", from_ref="dev")
    assert sorted(table.branches.list()) == ["child", "dev"]
    with pytest.raises(ERRORS):
        table.branches.delete("dev")
    assert sorted(table.branches.list()) == ["child", "dev"]
    table.branches.delete("child")
    assert sorted(table.branches.list()) == ["dev"]
    table.branches.delete("dev")
    assert table.branches.list() == {}
    with pytest.raises(ERRORS):
        table.branches.checkout("dev")
    assert ids(table) == [1, 2]


def test_gc_and_cleanup_keep_branch_files(module, db, tmp_path):
    table = db.create_table("t", [{"id": i, "text": f"row {i}", "vector": [float(i), 1.0]} for i in range(40)])
    table.optimize()
    fork_version = table.version
    dev = table.branches.create("dev")
    dev.add([{"id": 100, "text": "branch", "vector": [1.0, 1.0]}])
    dev.delete("id < 5")
    dev.optimize()
    branch_rows = ids(dev)
    table.add(rows(200))
    table.tags.create("main-kept", table.version)
    table.optimize(cleanup_older_than=NOW)
    assert ids(dev) == branch_rows
    assert 100 in branch_rows and 0 not in branch_rows
    # The branch's old versions were not cleaned up by main's cleanup.
    assert dev.version > 1
    old = table.branches.checkout("dev", fork_version)
    assert len(ids(old)) == 40
    # Cleaning the branch keeps main and the tagged main version.
    dev.optimize(cleanup_older_than=NOW)
    assert ids(dev) == branch_rows
    assert ids(table)[-1] == 200
    table.tags.delete("main-kept")
    table.branches.delete("dev")
    assert table.branches.list() == {}
    assert ids(table)[-1] == 200
    if module.__name__ == "arterydb":
        folder = tmp_path / "db" / "t.artery"
        names = sorted(p.name for p in folder.iterdir())
        assert not any(name.startswith("BRANCH-") for name in names)
        assert "COUNTERS" in names


def test_branches_persist_across_reopen(module, tmp_path):
    path = tmp_path / "db"
    db = module.connect(path)
    table = db.create_table("t", rows(1, 2))
    dev = table.branches.create("dev")
    dev.add(rows(3))
    dev.optimize()
    before = ids(dev)

    again = module.connect(path).open_table("t")
    assert again.current_branch() is None
    assert ids(again) == [1, 2]
    meta = again.branches.list()
    assert list(meta) == ["dev"] and meta["dev"]["parent_version"] == 1
    reopened = again.branches.checkout("dev")
    assert reopened.current_branch() == "dev"
    assert ids(reopened) == before
    pinned = again.branches.checkout("dev", 1)
    assert ids(pinned) == [1, 2]


# ArteryDB implements diff and cherry-pick; LanceDB's open-source build raises NotImplementedError.
def test_diff_and_cherry_pick(tmp_path):
    arterydb = importlib.import_module("arterydb")
    db = arterydb.connect(tmp_path / "db")
    table = db.create_table("t", rows(1, 2, 3))
    dev = table.branches.create("dev")
    dev.add(rows(4))
    dev.delete("id = 2")

    diff = table.branches.diff("dev")
    assert diff["branch"] == "dev"
    assert diff["parent_branch"] is None
    assert diff["base_version"] == 1
    assert diff["branch_version"] == dev.version
    assert diff["main_version"] == table.version
    assert diff["schema_changed"] is False
    assert diff["rows_added"] == 1 and diff["rows_deleted"] == 1
    assert diff["conflict"] is False

    before = ids(table)
    preview = table.branches.cherry_pick("dev", dry_run=True)
    assert preview["status"] == "dry_run"
    assert preview["rows_added"] == 1 and preview["rows_deleted"] == 1
    assert preview["version"] == table.version
    assert ids(table) == before

    applied = table.branches.cherry_pick("dev")
    assert applied["status"] == "applied"
    assert applied["version"] == table.version
    assert applied["rows_added"] == 1 and applied["rows_deleted"] == 1
    assert ids(table) == [1, 3, 4]
    assert ids(dev) == [1, 3, 4]

    # Updates replay as well.
    updater = table.branches.create("updater")
    updater.update(where="id = 1", values={"text": "changed"})
    result = table.branches.cherry_pick("updater")
    assert result["status"] == "applied"
    changed = [row["text"] for row in table.to_arrow().to_pylist() if row["id"] == 1]
    assert changed == ["changed"]


def test_diff_and_cherry_pick_conflicts(tmp_path):
    arterydb = importlib.import_module("arterydb")
    db = arterydb.connect(tmp_path / "db")
    table = db.create_table("t", rows(1, 2, 3))

    schema_branch = table.branches.create("schema")
    schema_branch.add_columns({"extra": "id * 2"})
    diff = table.branches.diff("schema")
    assert diff["schema_changed"] is True and diff["conflict"] is True
    result = table.branches.cherry_pick("schema")
    assert result["status"] == "failed" and result["reason"]
    assert "extra" not in table.schema.names
    assert table.version == 1

    deleter = table.branches.create("deleter")
    deleter.delete("id = 3")
    table.delete("id = 3")
    before = table.version
    diff = table.branches.diff("deleter")
    assert diff["conflict"] is True and diff["reason"]
    result = table.branches.cherry_pick("deleter")
    assert result["status"] == "failed"
    assert table.version == before
    assert ids(table) == [1, 2]

    # A branch forked from another branch is not forked from main.
    table2 = db.create_table("t2", rows(1, 2))
    base = table2.branches.create("base")
    base.add(rows(3))
    nested = table2.branches.create("nested", from_ref="base")
    diff = table2.branches.diff("nested")
    assert diff["parent_branch"] == "base" and diff["conflict"] is True
    result = table2.branches.cherry_pick("nested")
    assert result["status"] == "failed"
    assert ids(table2) == [1, 2]
    assert nested.current_branch() == "nested"


def test_async_branches(tmp_path):
    arterydb = importlib.import_module("arterydb")

    async def run():
        db = await arterydb.connect_async(tmp_path / "db")
        table = await db.create_table("t", rows(1, 2))
        assert await table.current_branch() is None
        assert await table.branches.list() == {}
        dev = await table.branches.create("dev")
        assert await dev.current_branch() == "dev"
        await dev.add(rows(3))
        assert sorted((await dev.to_arrow())["id"].to_pylist()) == [1, 2, 3]
        assert sorted((await table.to_arrow())["id"].to_pylist()) == [1, 2]
        diff = await table.branches.diff("dev")
        assert diff["rows_added"] == 1 and diff["rows_deleted"] == 0
        preview = await table.branches.cherry_pick("dev", dry_run=True)
        assert preview["status"] == "dry_run"
        applied = await table.branches.cherry_pick("dev")
        assert applied["status"] == "applied"
        assert sorted((await table.to_arrow())["id"].to_pylist()) == [1, 2, 3]
        pinned = await table.branches.checkout("dev", 1)
        assert await pinned.current_branch() == "dev"
        assert await pinned.version() == 1
        assert sorted((await pinned.to_arrow())["id"].to_pylist()) == [1, 2]
        assert sorted(await table.branches.list()) == ["dev"]
        await table.branches.delete("dev")
        assert await table.branches.list() == {}

    asyncio.run(run())


def test_branch_methods_match_on_tables(tmp_path):
    """The branch's own Table handles flags, tags, versions and checkout work against its history."""
    arterydb = importlib.import_module("arterydb")
    db = arterydb.connect(tmp_path / "db")
    table = db.create_table("t", rows(1, 2))
    dev = table.branches.create("dev")
    dev.add(rows(3))
    dev.add(rows(4))
    assert [v["version"] for v in dev.list_versions()] == [1, 2, 3]
    dev.checkout(2)
    assert ids(dev) == [1, 2, 3]
    dev.checkout_latest()
    assert ids(dev) == [1, 2, 3, 4]
    dev.restore(2)
    assert ids(dev) == [1, 2, 3]
    assert ids(table) == [1, 2]
