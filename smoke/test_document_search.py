"""Retrieval for a chatbot: cut documents into passages, find the ones a question needs, keep them current."""

import datetime

import numpy as np
import pytest
from corpus import Embedder, nearest, recall, reference_chunks, words

# A question, and the topic of the language reference that answers it.
QUESTIONS = [
    ("context manager entered and exited by the with statement", "with"),
    ("how does the global statement rebind a name", "global"),
    ("lambda expressions create anonymous functions", "lambda"),
    ("import statement loads a module and binds a name", "import"),
    ("assert statement debugging assertions", "assert"),
    ("yield expression in a generator function", "yield"),
    ("raise re-raises the exception that is currently being handled", "raise"),
    ("slicing selects a range of items in a sequence", "slicings"),
    ("format specification mini-language width precision", "formatstrings"),
    ("break terminates the nearest enclosing loop", "break"),
]


@pytest.fixture(scope="module")
def chunks():
    return [{"id": i, **chunk} for i, chunk in enumerate(reference_chunks())]


@pytest.fixture(scope="module")
def embed(chunks):
    return Embedder(chunk["text"] for chunk in chunks)


@pytest.fixture(scope="module")
def vectors(chunks, embed):
    return np.stack([embed(chunk["text"]) for chunk in chunks])


@pytest.fixture(scope="module")
def table(shared_db, chunks, vectors):
    table = shared_db.create_table("docs", data=[{**c, "vector": v} for c, v in zip(chunks, vectors)])
    table.create_fts_index("text")
    return table


def fresh(db, embed, texts, **columns):
    """A small table of its own for a test that changes rows."""
    rows = [{"id": i, "source": "a", "text": t, "vector": embed(t), **columns} for i, t in enumerate(texts)]
    table = db.create_table("docs", data=rows)
    table.create_fts_index("text")
    return table


def test_a_question_finds_the_passages_nearest_to_it(table, vectors, embed, timed):
    found, exact = [], []
    for question, _ in QUESTIONS * 5:
        query = embed(question)
        with timed("documents: vector search"):
            rows = table.search(query).metric("cosine").limit(10).to_list()
        found.append([row["id"] for row in rows])
        exact.append(nearest(vectors, query, 10))
    assert recall(found, exact) >= 0.95


def test_hybrid_search_brings_up_the_right_document(table, embed, timed):
    missed = []
    for question, source in QUESTIONS:
        with timed("documents: hybrid search"):
            rows = table.search(query_type="hybrid").vector(embed(question)).text(question).limit(5).to_list()
        if source not in {row["source"] for row in rows}:
            missed.append(question)
    assert len(missed) <= 1, missed


def test_every_passage_with_a_word_is_found(table, chunks, timed):
    for word in ("metaclass", "coroutine", "slicing", "bytecode"):
        with timed("documents: text search"):
            rows = table.search(word, query_type="fts").limit(5000).to_list()
        assert {c["id"] for c in chunks if word in words(c["text"])} <= {row["id"] for row in rows}
        scores = [row["_score"] for row in rows]
        assert scores == sorted(scores, reverse=True)


def test_a_question_about_one_document_stays_in_it(table, chunks, vectors, embed, timed):
    inside = np.array([c["source"] == "formatstrings" for c in chunks])
    for question, _ in QUESTIONS:
        query = embed(question)
        with timed("documents: search in one document"):
            rows = table.search(query).metric("cosine").where("source = 'formatstrings'").limit(5).to_list()
        assert [row["id"] for row in rows] == nearest(vectors, query, 5, allowed=inside)
        [first, *_] = (
            table.search(query_type="hybrid").vector(query).text("width").where("source = 'formatstrings'").to_list()
        )
        assert first["source"] == "formatstrings"


def test_context_can_be_widened_with_neighboring_passages(table):
    [hit] = table.search().where("source = 'with' AND page = 1").to_list()
    around = table.search().where(f"source = 'with' AND page BETWEEN {hit['page'] - 1} AND {hit['page'] + 1}").to_list()
    assert sorted(row["page"] for row in around) == [0, 1, 2]


def test_an_edited_document_replaces_its_old_passages(db, embed):
    table = fresh(db, embed, ["the office opens at nine", "parking is free"])
    table.add([{"id": 9, "source": "b", "text": "lunch is at noon", "vector": embed("lunch is at noon")}])
    table.delete("source = 'a'")
    text = "the office opens at ten"
    table.add([{"id": 10, "source": "a", "text": text, "vector": embed(text)}])
    for _ in range(2):
        rows = table.search(query_type="hybrid").vector(embed(text)).text("office opens").limit(5).to_list()
        assert rows[0]["id"] == 10
        assert {row["id"] for row in rows} == {9, 10}
        table.optimize()


def test_repeated_boilerplate_does_not_hide_other_passages(db, chunks, vectors, embed):
    """Every page has the same footer, so a fifth of the passages are identical."""
    stored = vectors.copy()
    stored[::5] = embed("copyright all rights reserved")
    table = db.create_table("docs", data=[{"id": c["id"], "vector": v} for c, v in zip(chunks, stored)])
    table.optimize()
    queries = [embed(question) for question, _ in QUESTIONS]
    found = [[r["id"] for r in table.search(q).metric("cosine").limit(10).to_list()] for q in queries]
    assert recall(found, [nearest(stored, q, 10) for q in queries]) >= 0.9


@pytest.mark.gap("text search looks in every string column, not only the indexed one", raises=AssertionError)
def test_only_the_indexed_column_is_searched(db, embed):
    texts = ("the hr team hires", "parking is free", "lunch is at noon")
    rows = [
        {"id": i, "file": f"{name}.pdf", "text": t, "vector": embed(t)}
        for i, (name, t) in enumerate(zip(("a", "hr", "b"), texts))
    ]
    table = db.create_table("docs", data=rows)
    table.create_fts_index("text")
    assert [row["id"] for row in table.search("hr", query_type="fts").to_list()] == [0]


@pytest.mark.gap("text search does not match other forms of a word", raises=AssertionError)
def test_a_question_matches_other_forms_of_a_word(db, embed):
    table = fresh(db, embed, ["refunds are processed weekly", "parking is free"])
    assert [row["id"] for row in table.search("refund", query_type="fts").to_list()] == [0]


@pytest.mark.gap("text search does not ignore accents", raises=AssertionError)
def test_a_question_typed_without_accents_matches(db, embed):
    table = fresh(db, embed, ["le café est fermé", "le parking est gratuit"])
    assert [row["id"] for row in table.search("cafe ferme", query_type="fts").to_list()] == [0]


@pytest.mark.gap("a list of strings cannot be stored")
def test_only_passages_a_reader_may_see(db, embed):
    rows = [
        {"id": 0, "groups": ["staff", "hr"], "vector": embed("salaries")},
        {"id": 1, "groups": ["staff"], "vector": embed("parking")},
    ]
    table = db.create_table("docs", data=rows)
    assert [r["id"] for r in table.search(embed("pay")).where("array_has(groups, 'hr')").to_list()] == [0]


@pytest.mark.gap("a timestamp cannot be stored")
def test_only_documents_changed_since_a_date(db, embed):
    rows = [{"id": day, "changed": datetime.datetime(2026, 1, day), "vector": embed(str(day))} for day in range(1, 9)]
    table = db.create_table("docs", data=rows)
    recent = table.search().where("changed >= timestamp '2026-01-07 00:00:00'").to_list()
    assert [row["id"] for row in recent] == [7, 8]


@pytest.mark.gap("a nested column cannot be stored")
def test_metadata_kept_as_a_nested_object(db, embed):
    table = db.create_table("docs", data=[{"id": 1, "metadata": {"page": 3, "file": "a.pdf"}, "vector": embed("a")}])
    assert [row["metadata"]["file"] for row in table.search().where("metadata.page = 3").to_list()] == ["a.pdf"]


@pytest.mark.gap("arterydb.pydantic does not exist")
def test_a_schema_declared_as_a_pydantic_model(lib, db, embed):
    import importlib

    models = importlib.import_module(f"{lib.__name__}.pydantic")

    class Passage(models.LanceModel):
        text: str
        vector: models.Vector(256)

    table = db.create_table("docs", schema=Passage)
    table.add([Passage(text="parking is free", vector=embed("parking"))])
    assert table.search(embed("parking")).limit(1).to_pydantic(Passage)[0].text == "parking is free"
