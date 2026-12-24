"""An assistant's long-term memory: a write after every turn, read back at once, one table for all users."""

import numpy as np
import pytest
from corpus import Embedder, functions, nearest

TURNS = 300
USERS = ("ana", "bo", "cy")


@pytest.fixture(scope="module")
def notes():
    return [f.splitlines()[0] for f in dict.fromkeys(row["doc"] for row in functions())][:TURNS]


@pytest.fixture(scope="module")
def embed(notes):
    return Embedder(notes)


def memory(i, note, embed):
    return {
        "id": i,
        "user": USERS[i % 3],
        "at": 1.7e9 + i,
        "kind": "fact",
        "text": note,
        "weight": 1.0,
        "vector": embed(note),
    }


@pytest.fixture
def table(db, notes, embed):
    table = db.create_table("memory", data=[memory(i, note, embed) for i, note in enumerate(notes)])
    table.create_fts_index("text")
    return table


def test_each_memory_is_found_right_after_it_is_written(db, notes, embed, timed):
    table = db.create_table("memory", data=[memory(0, notes[0], embed)])
    vectors = [embed(notes[0])]
    for i, note in enumerate(notes[1:], 1):
        row = memory(i, note, embed)
        with timed("memory: write one"):
            table.add([row])
        vectors.append(row["vector"])
        with timed("memory: recall for one user"):
            rows = table.search(row["vector"]).metric("cosine").where(f"user = '{row['user']}'").limit(3).to_list()
        mine = np.arange(i + 1) % 3 == i % 3
        assert rows[0]["_distance"] == pytest.approx(0, abs=1e-5)
        assert len(rows) == min(3, mine.sum()) and all(r["user"] == row["user"] for r in rows)
        if i % 50 == 0:
            exact = nearest(np.stack(vectors), row["vector"], 3, allowed=mine)
            assert {r["id"] for r in rows} == set(exact)
            table.optimize()
    assert table.count_rows() == len(notes)


def test_memories_outlive_the_program(lib, db, table, tmp_path, notes, embed, timed):
    del table
    with timed("memory: open and first recall"):
        rows = lib.connect(tmp_path).open_table("memory").search(embed(notes[7])).limit(1).to_list()
    assert rows[0]["text"] == notes[7]


def test_forgetting_a_user_leaves_nothing_of_theirs(table, notes, embed):
    others = table.count_rows("user != 'bo'")
    table.delete("user = 'bo'")
    for _ in range(2):
        assert table.count_rows() == others
        assert table.search(embed(notes[1])).where("user = 'bo'").to_list() == []
        assert all(row["user"] != "bo" for row in table.search(embed(notes[1])).limit(1000).to_list())
        assert all(row["user"] != "bo" for row in table.search(notes[1], query_type="fts").limit(1000).to_list())
        table.optimize()


def test_a_forgotten_users_words_leave_the_files(table, tmp_path):
    """A request to erase personal data is not met while the old text can be read from the disk."""
    from datetime import timedelta

    secret = "zanzibar-passport-4711"
    table.add([{**table.search().where("id = 1").to_list()[0], "id": 9999, "text": secret}])
    table.delete("id = 9999")
    if hasattr(table, "cleanup_old_versions"):
        table.optimize(cleanup_older_than=timedelta(0), delete_unverified=True)
    else:
        table.optimize()
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and secret.encode() in p.read_bytes()]


def test_the_latest_memories_of_a_user(table):
    rows = table.search().where(f"user = 'ana' AND at >= {1.7e9 + TURNS - 9}").select(["id", "at"]).to_list()
    assert sorted(row["id"] for row in rows) == [i for i in range(TURNS - 9, TURNS) if i % 3 == 0]


def test_a_memory_corrected_by_hand(table, embed):
    [row] = table.search().where("id = 5").to_list()
    table.delete("id = 5")
    table.add([{**row, "text": "prefers tea", "vector": embed("prefers tea")}])
    [found] = table.search().where("id = 5").to_list()
    assert found["text"] == "prefers tea" and table.count_rows() == TURNS


def test_quotes_and_emoji_in_what_users_say(table, embed):
    text = 'l\'été, she said "ça va" 👩‍👩‍👧 — 100% \\ sure; DROP TABLE\n\ttabs'
    table.add([{**memory(9000, text, embed), "user": "o'neil"}])
    [row] = table.search(embed(text)).where("user = 'o''neil'").to_list()
    assert row["text"] == text


@pytest.mark.gap("update does not exist")
def test_a_memory_gains_weight_when_used(table):
    table.update(where="id = 5", values={"weight": 2.0})
    table.update(where="user = 'bo'", values_sql={"weight": "weight * 0.5"})
    assert [row["weight"] for row in table.search().where("id IN (5, 1)").to_list()] in ([2.0, 0.5], [0.5, 2.0])


@pytest.mark.gap("distance_range does not exist")
def test_only_memories_close_enough_to_matter(table, notes, embed):
    rows = table.search(embed(notes[3])).metric("cosine").distance_range(0.0, 0.01).to_list()
    assert rows and all(row["_distance"] < 0.01 for row in rows)


@pytest.mark.gap("connect_async does not exist")
def test_an_async_agent(lib, tmp_path, embed):
    import asyncio

    async def turn():
        db = await lib.connect_async(tmp_path / "async")
        table = await db.create_table("memory", data=[{"id": 1, "vector": embed("tea").tolist()}])
        return await table.query().nearest_to(embed("tea").tolist()).limit(1).to_list()

    assert asyncio.run(turn())[0]["id"] == 1
