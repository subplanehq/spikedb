"""Search over a code base: by what a function does, by the names in it, and by where it lives."""

import numpy as np
import pytest
from corpus import Embedder, functions, nearest, recall


@pytest.fixture(scope="module")
def code():
    return [{"id": i, **f} for i, f in enumerate(functions())]


@pytest.fixture(scope="module")
def embed(code):
    return Embedder(f["doc"] for f in code)


@pytest.fixture(scope="module")
def vectors(code, embed):
    return np.stack([embed(f["doc"]) for f in code])


@pytest.fixture(scope="module")
def table(shared_db, code, vectors):
    table = shared_db.create_table("code", data=[{**f, "vector": v} for f, v in zip(code, vectors)])
    table.create_fts_index("code")
    return table


def test_source_comes_back_exactly_as_stored(table, code):
    stored = table.search().select(["id", "code"]).to_list()
    assert {row["id"]: row["code"] for row in stored} == {f["id"]: f["code"] for f in code}


def test_what_a_function_does(table, vectors, embed, timed):
    questions = [
        "return the median of numeric data",
        "copy a file with its permission bits",
        "create a temporary directory",
        "parse command line arguments",
        "encode bytes using base64",
        "send mail over smtp",
        "return a random integer in a range",
        "split a path into a pair",
    ]
    found, exact = [], []
    for question in questions * 3:
        with timed("code: vector search"):
            rows = table.search(embed(question)).metric("cosine").limit(10).select(["id", "path", "name"]).to_list()
        found.append([row["id"] for row in rows])
        exact.append(nearest(vectors, embed(question), 10))
    assert recall(found, exact) >= 0.95


def test_a_name_in_the_source(table, code, timed):
    for word in ("bisect", "heappop", "getpeername"):
        with timed("code: text search"):
            rows = table.search(word, query_type="fts").limit(1000).select(["id", "code", "_score"]).to_list()
        assert rows and all(word in row["code"].lower() for row in rows)


def test_an_error_message_pasted_whole(table, code):
    message = "I/O operation on closed file."
    holders = {f["id"] for f in code if message in f["code"]}
    rows = table.search(f'ValueError: "{message}"'.replace('"', ""), query_type="fts").limit(10).to_list()
    assert holders & {row["id"] for row in rows}


@pytest.mark.parametrize(
    "where, holds",
    [
        ("path = 'ssl.py' OR path LIKE 'sock%'", lambda f: f["path"] == "ssl.py" or f["path"].startswith("sock")),
        ("name LIKE '\\_\\_%' AND line > 500", lambda f: f["name"].startswith("__") and f["line"] > 500),
        (
            "path NOT IN ('os.py', 'typing.py') AND line <= 40",
            lambda f: f["path"] not in ("os.py", "typing.py") and f["line"] <= 40,
        ),
    ],
)
def test_only_some_files(table, code, vectors, embed, where, holds):
    allowed = np.array([holds(f) for f in code])
    assert table.count_rows(where) == allowed.sum()
    query = embed("open a file")
    rows = table.search(query).metric("cosine").where(where).limit(10).to_list()
    assert recall([[row["id"] for row in rows]], [nearest(vectors, query, 10, allowed=allowed)]) >= 0.9


def test_saving_a_file_indexes_it_again(db, code, vectors, embed, timed):
    table = db.create_table("code", data=[{**f, "vector": v} for f, v in zip(code, vectors)])
    table.optimize()
    mine = [f for f in code if f["path"] == "shutil.py"]
    for edit in range(5):
        with timed("code: replace one file"):
            table.delete("path = 'shutil.py'")
            table.add([{**f, "line": f["line"] + edit, "vector": vectors[f["id"]]} for f in mine])
        rows = table.search().where("path = 'shutil.py'").to_list()
        assert sorted((r["id"], r["line"]) for r in rows) == sorted((f["id"], f["line"] + edit) for f in mine)
    assert table.count_rows() == len(code)
