"""A help desk: group similar tickets, answer from solved ones, and report on them."""

import datetime

import pyarrow as pa
import pytest
from corpus import Embedder

PROBLEMS = ("cannot log in after password reset", "invoice shows the wrong amount", "app crashes on startup",
            "package arrived damaged", "refund has not arrived")  # fmt: skip
TICKETS = 2_000

embed = Embedder(PROBLEMS)


@pytest.fixture(scope="module")
def tickets():
    return [
        {
            "id": i,
            "problem": i % 5,
            "text": f"{PROBLEMS[i % 5]} since version {i % 13}",
            "assignee": None if i % 4 == 0 else f"agent{i % 7}",
            "open": i % 3 == 0,
            "hours": None if i % 3 == 0 else i / 10,
            "vector": embed(PROBLEMS[i % 5] + (" please help" if i % 2 else "")),
        }
        for i in range(TICKETS)
    ]


@pytest.fixture
def table(db, tickets):
    schema = pa.schema(
        [
            pa.field("id", pa.int64(), nullable=False),
            pa.field("problem", pa.int64()),
            pa.field("text", pa.string()),
            pa.field("assignee", pa.string()),
            pa.field("open", pa.bool_()),
            pa.field("hours", pa.float64()),
            pa.field("vector", pa.list_(pa.float32(), 256)),
        ]
    )
    table = db.create_table("tickets", data=tickets, schema=schema)
    table.create_fts_index("text")
    return table


def test_solved_tickets_like_a_new_one(table, timed):
    for problem, text in enumerate(PROBLEMS):
        with timed("tickets: solved ones like this"):
            rows = table.search(embed(text)).metric("cosine").where("NOT open AND hours < 100").limit(20).to_list()
        assert len(rows) == 20 and all(r["problem"] == problem and not r["open"] and r["hours"] < 100 for r in rows)


def test_the_unassigned_queue(table, tickets):
    where = "open AND assignee IS NULL"
    assert [row["id"] for row in table.search().where(where).to_list()] == [
        t["id"] for t in tickets if t["open"] and t["assignee"] is None
    ]


def test_closing_a_ticket(table):
    [ticket] = table.search().where("id = 3").to_list()
    table.delete("id = 3")
    table.add([{**ticket, "open": False, "hours": 0.5}])
    assert table.count_rows("id = 3 AND NOT open") == 1 and table.count_rows() == TICKETS


def test_a_report_in_pandas_and_polars(table, tickets):
    frame = table.search().where("hours IS NOT NULL").select(["problem", "hours"]).to_pandas()
    mean = frame.groupby("problem")["hours"].mean()
    solved = [t["hours"] for t in tickets if t["problem"] == 1 and t["hours"] is not None]
    assert mean[1] == pytest.approx(sum(solved) / len(solved))
    assert table.search().where("open").limit(None).to_polars().height == sum(t["open"] for t in tickets)


def test_old_tickets_are_deleted_and_space_is_reused(table, tickets):
    assert table.delete("id < 1500 AND NOT open").num_deleted_rows == 1000
    table.optimize()
    assert table.count_rows() == 1000
    assert {r["id"] for r in table.to_arrow().to_pylist()} == {t["id"] for t in tickets if t["open"] or t["id"] >= 1500}


@pytest.mark.gap("a timestamp cannot be stored")
def test_tickets_opened_this_week(db):
    start = datetime.datetime(2026, 3, 1, tzinfo=datetime.timezone.utc)
    rows = [{"id": i, "opened": start + datetime.timedelta(days=i), "vector": [0.0, 1.0]} for i in range(30)]
    table = db.create_table("tickets", data=rows)
    assert table.count_rows("opened >= timestamp '2026-03-25 00:00:00'") == 6


@pytest.mark.gap("a search returns stored columns only")
def test_only_the_columns_a_page_needs(table):
    [row] = table.search().where("id = 10").select({"ticket": "id", "days": "hours / 24"}).to_list()
    assert row["ticket"] == 10 and row["days"] == pytest.approx(1 / 24)
