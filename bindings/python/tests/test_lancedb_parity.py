"""One set of tests, run against LanceDB itself and against ArteryDB: the drop-in promise."""

import asyncio
import datetime
import decimal
import importlib
import threading

import pyarrow as pa
import pytest

ROWS = [
    {"id": 0, "text": "red fish", "vector": [0.0, 1.0], "tag": "b", "x": 0.0, "ok": False},
    {"id": 1, "text": "blue fish", "vector": [1.0, 1.0], "tag": "a", "x": 0.5, "ok": True},
    {"id": 2, "text": "red dog", "vector": [2.5, 1.0], "tag": "b", "x": 1.0, "ok": False},
    {"id": 3, "text": "cat", "vector": [4.0, 1.0], "tag": "a", "x": 1.5, "ok": True},
    {"id": 4, "text": "bird's nest", "vector": [6.0, 1.0], "tag": "b", "x": 2.0, "ok": False},
]


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture
def db(module, tmp_path):
    return module.connect(tmp_path / "db")


@pytest.fixture
def table(db):
    return db.create_table("t", data=ROWS)


def ids(query):
    return [row["id"] for row in query.to_list()]


def test_rows_and_schema_round_trip(table):
    assert table.to_arrow().to_pylist() == ROWS
    assert table.schema.names == ["id", "text", "vector", "tag", "x", "ok"]
    assert table.schema.field("vector").type == pa.list_(pa.float32(), 2)
    assert table.schema.field("id").type == pa.int64()
    assert len(table) == 5


def test_vector_search(table):
    first, second = table.search([1.0, 1.0]).limit(2).to_list()
    assert first == {**ROWS[1], "_distance": 0.0}
    assert second == {**ROWS[0], "_distance": 1.0}
    assert len(table.search([1.0, 1.0]).to_list()) == 5


@pytest.mark.parametrize("metric, order, best", [("l2", [1, 0], 0.0), ("cosine", [1, 2], 0.0), ("dot", [4, 3], -6.0)])
def test_metrics_report_the_same_distance(table, metric, order, best):
    query = table.search([1.0, 1.0]).metric(metric).limit(2)
    assert ids(query) == order
    assert query.to_list()[0]["_distance"] == pytest.approx(best, abs=1e-6)


def test_accepts_numpy_and_arrow_vectors(table):
    numpy = pytest.importorskip("numpy")
    assert ids(table.search(numpy.array([1.0, 1.0])).limit(1)) == [1]
    assert ids(table.search(pa.array([1.0, 1.0])).limit(1)) == [1]


@pytest.mark.parametrize(
    "where, expected",
    [
        ("id > 2", [3, 4]),
        ("tag = 'a'", [1, 3]),
        ("tag = 'a' AND x >= 1.5", [3]),
        ("tag IN ('b') OR ok", [0, 1, 2, 3, 4]),
        ("NOT ok", [0, 2, 4]),
        ("text = 'bird''s nest'", [4]),
        ("id = 99", []),
    ],
)
def test_where(table, where, expected):
    assert sorted(ids(table.search([0.0, 0.0]).where(where).limit(5))) == expected
    assert ids(table.search().where(where)) == expected
    assert table.count_rows(where) == len(expected)


def test_filter_runs_before_ranking(table):
    assert ids(table.search([0.0, 1.0]).where("id >= 3").limit(1)) == [3]


def test_repeated_where_clauses_must_all_match(table):
    assert ids(table.search().where("id = 1 OR id = 3").where("x > 1")) == [3]


def test_select_row_id_and_offset(table):
    query = lambda: table.search([1.0, 1.0]).select(["id"]).limit(1)
    assert query().to_list() == [{"id": 1, "_distance": 0.0}]
    assert query().with_row_id(True).to_arrow().column_names == ["id", "_distance", "_rowid"]
    assert ids(query().offset(1)) == [0]
    assert ids(table.search().select(["id"]).limit(2).offset(4)) == [4]


def test_full_text_search(table):
    table.create_fts_index("text")
    rows = table.search("red", query_type="fts").limit(3).to_list()
    assert sorted(row["id"] for row in rows) == [0, 2]
    assert all(row["_score"] > 0 for row in rows)
    assert ids(table.search("cat").limit(3)) == [3]


FORMS = [
    "Refunds for the running customers", "a refund because others paid", "Le Café est fermé", "x" * 39 + " " + "y" * 40,
    "Les élèves étaient fermés", "self.parseHTTP2_reply -> x",
    "南京市长江大桥 to foo.bar", "東京都 für ภาษาไทย",
]


@pytest.mark.parametrize("options, found", [
    ({}, {"refund": [0, 1], "run": [0], "customer": [0], "cafe": [2], "the": [], "x" * 39: [3], "y" * 40: []}),
    ({"language": "French"}, {"élève": [4], "eleves": [4], "fermées": [2, 4], "les": [], "étaient": [], "the": [0]}),
    ({"language": "German", "stem": False}, {"for": [0], "est": [2]}),
    ({"stem": False}, {"refund": [1], "refunds": [0], "CAFE": [2], "the": []}),
    ({"remove_stop_words": False}, {"the": [0], "refund": [0, 1]}),
    ({"ascii_folding": False}, {"cafe": [], "café": [2]}),
    ({"lower_case": False, "stem": False}, {"refunds": [], "Refunds": [0]}),
    ({"max_token_length": None}, {"y" * 40: [3]}),
    ({"max_token_length": 7}, {"refund": [1], "running": []}),
    ({"custom_stop_words": ["refund", "Customer", "paid"]}, {"refund": [], "refunds": [], "customers": [0], "paid": [], "the": [0]}),
    ({"custom_stop_words": []}, {"refund": [0, 1], "the": [0]}),
    ({"custom_stop_words": ["the"], "remove_stop_words": False}, {"the": [0]}),
    ({"base_tokenizer": "whitespace"}, {"refund": [0, 1]}),
    ({"base_tokenizer": "raw", "stem": False}, {"le cafe est ferme": [2], "cafe": []}),
    ({"base_tokenizer": "ngram"}, {"fund": [0, 1], "caf": [2], "HTTP": [5], "é e": [2], "zz": []}),
    ({"base_tokenizer": "ngram", "ngram_min_length": 2, "ngram_max_length": 4, "prefix_only": True}, {"re": [0], "HTTP": [], "leeward": [2, 4]}),
    ({"base_tokenizer": "icu"}, {"南京市": [6], "南京": [], "長江": [], "都": [7], "ไทย": [7], "bar": [], "foo.bar": [6], "refund": [0, 1], "für": [], "les": []}),
    ({"base_tokenizer": "icu/split", "language": "French"}, {"bar": [6], "长江": [6], "élève": [4], "the": []}),
])
def test_text_index_settings(db, options, found):
    check_text_settings(db, lambda table: table.create_fts_index("text", **options), found)


@pytest.mark.parametrize("options, found", [
    ({"analyzer": "code"}, {"parseHTTP2_reply": [5], "reply": [], "->": [], "the": [0], "refund": [1]}),
    ({"analyzer": "code", "split_identifiers": True, "index_operators": True}, {"http": [5], "2": [5], "->": [5], "parsehttp2_reply": [5]}),
    ({"base_tokenizer": "code", "split_identifiers": True, "split_on_numerics": False, "preserve_original": False}, {"http2": [5], "parsehttp2_reply": [5], "2": []}),
    ({"analyzer": "text", "base_tokenizer": "ngram", "ngram_max_length": 300}, {"fund": [0, 1]}),
])
def test_text_index_configs(module, db, options, found):
    index = importlib.import_module(f"{module.__name__}.index")
    check_text_settings(db, lambda table: table.create_index("text", config=index.FTS(**options)), found)


def check_text_settings(db, pick, found):
    table = db.create_table("t", data=[{"id": i, "text": t} for i, t in enumerate(FORMS)])
    pick(table)
    assert {q: sorted(ids(table.search(q, query_type="fts"))) for q in found} == found


@pytest.mark.parametrize("options", [
    {"language": "Klingon"}, {"split_identifiers": True}, {"analyzer": "code", "base_tokenizer": "ngram"},
    {"analyzer": "text", "base_tokenizer": "code"}, {"analyzer": "prose"},
    {"base_tokenizer": "ngram", "ngram_min_length": 0}, {"base_tokenizer": "ngram", "ngram_min_length": 4},
])
def test_text_settings_that_make_no_sense(module, db, options):
    index = importlib.import_module(f"{module.__name__}.index")
    table = db.create_table("t", data=[{"id": 0, "text": "a"}])
    with pytest.raises(ValueError):
        table.create_index("text", config=index.FTS(**options))


STOP_WORDS = (
    "a about above after again against all am an and any are as at be because been before being below between both "
    "but by can did do does doing down during each few for from further had has have having he her here hers "
    "herself him himself his how i if in into is it its itself just me more most my myself now of off on once only "
    "or other our ours ourselves out over own re same she should so some such than that the their theirs them "
    "themselves then there these they this those through to too under until up very was we were what when where "
    "which while who whom why will with you your yours yourself yourselves "
).split()


def test_leaves_out_english_stop_words_and_no_others(db):
    others = ["won", "don", "shan", "isn", "ain", "ll", "ve", "t", "us", "may", "might", "must", "shall", "upon", "yes", "also"]
    table = db.create_table("t", data=[{"id": i, "text": word} for i, word in enumerate(STOP_WORDS + others)])
    table.create_fts_index("text", stem=False)
    assert [w for w in STOP_WORDS + others if table.search(w, query_type="fts").to_list()] == others


STORIES = [
    ("The quick brown fox jumps over the lazy dog", "animals"), ("quick, then the brown one", "quick quick"),
    ("a brown quick fix", "fox"), ("puppy love", "kittens"), ("poppy fields and a puppet", "puppy"),
    ("quick brown", "the running puppies"), ("Running with the foxes", "brown bread"),
]


@pytest.fixture
def stories(db):
    table = db.create_table("s", data=[{"id": i, "text": text, "title": title} for i, (text, title) in enumerate(STORIES)])
    table.create_fts_index("text", with_position=True)
    table.create_fts_index("title", with_position=True, stem=False)
    return table


@pytest.mark.parametrize("ask, found", [
    (lambda q: q.PhraseQuery("quick brown", "text"), {0: 0.817, 5: 1.332}),
    (lambda q: q.PhraseQuery("quick the brown", "text"), {}),
    (lambda q: q.PhraseQuery("quick brown", "text", slop=2), {0: 0.817, 1: 1.151, 5: 1.332}),
    (lambda q: q.PhraseQuery("jump over the lazy", "text"), {0: 2.376}),
    (lambda q: q.PhraseQuery("fox quick", "text", slop=9), {}),
    (lambda q: q.MatchQuery("quick fox", "text", operator="AND"), {0: 1.234}),
    (lambda q: q.MatchQuery("puppy", "title", fuzziness=2), {4: 1.908}),
    (lambda q: q.MatchQuery("puppi", "text", fuzziness=1), {3: 1.938, 4: 1.674}),
    (lambda q: q.MatchQuery("puppi", "text", fuzziness=1, prefix_length=2), {3: 1.938}),
    (lambda q: q.MatchQuery("quikc", "text", fuzziness=1), {}),
    (lambda q: q.MatchQuery("puppy", "text", fuzziness=None), {3: 1.938}),
    (lambda q: q.MatchQuery("puppy quick", "text", boost=2.0, max_expansions=1, fuzziness=2), {4: 3.348}),
    (lambda q: q.BoostQuery(q.MatchQuery("quick", "text"), q.MatchQuery("fox", "text")), {0: -0.004, 1: 0.575, 2: 0.575, 5: 0.666}),
    (lambda q: q.BoostQuery(q.MatchQuery("quick", "text"), q.MatchQuery("fox", "text"), negative_boost=5.0), {0: -3.719, 1: 0.575, 2: 0.575, 5: 0.666}),
    (lambda q: q.MultiMatchQuery("quick fox", ["text", "title"], boosts=[1.0, 3.0]), {0: 1.234, 1: 6.207, 2: 5.724, 5: 0.666, 6: 1.347}),
    (lambda q: q.MultiMatchQuery("quick puppy", ["text", "title"], operator="AND"), {}),
    (lambda q: q.MatchQuery("quick", "text") & q.MatchQuery("fox", "text"), {0: 1.234}),
    (lambda q: q.MatchQuery("puppy", "text") | q.PhraseQuery("brown bread", "title"), {3: 1.938, 6: 2.877}),
    (lambda q: q.BooleanQuery([
        (q.Occur.MUST, q.MatchQuery("quick", "text")), (q.Occur.SHOULD, q.MatchQuery("quick", "title")),
        (q.Occur.MUST_NOT, q.PhraseQuery("quick brown", "text")),
    ]), {1: 2.644, 2: 0.575}),
])
def test_text_queries(module, stories, ask, found):
    rows = stories.search(ask(importlib.import_module(f"{module.__name__}.query"))).to_list()
    assert {row["id"]: row["_score"] for row in rows} == pytest.approx(found, abs=0.002)


def test_strings_as_text_queries(module, stories):
    def found(query, **more):
        return sorted(ids(stories.search(query, query_type="fts", fts_columns="text", **more)))

    assert found('"quick brown"') == [0, 5]
    assert found('"quick" brown') == found("quick brown") == [0, 1, 2, 5]
    assert found("quick fox", operator="AND") == [0]
    assert found("") == found('""') == found('"') == []
    assert sorted(ids(stories.search("quick brown", query_type="fts", fts_columns="text").phrase_query())) == [0, 5]
    assert sorted(ids(stories.search("quick", query_type="fts", fts_columns=["text", "title"]))) == [0, 1, 2, 5]
    query = importlib.import_module(f"{module.__name__}.query")
    for wrong in ({"operator": "XOR"}, {"query_type": "vector", "operator": "AND"}):
        with pytest.raises(ValueError):
            stories.search("quick", **wrong).to_list()
    with pytest.raises(ValueError, match="operator requires a string"):
        stories.search(query.MatchQuery("quick", "text"), query_type="fts", operator="AND").to_list()
    for wrong in (query.BooleanQuery([]), query.BooleanQuery([(query.Occur.MUST_NOT, query.MatchQuery("quick", "text"))]), query.MatchQuery("quick", "text", boost=-1.0)):
        with pytest.raises(ValueError):
            stories.search(wrong).to_list()


def test_phrases_need_positions(module, db):
    table = db.create_table("t", data=[{"id": 0, "text": "quick brown"}])
    table.create_fts_index("text")
    with pytest.raises(ValueError, match="position"):
        table.search('"quick brown"', query_type="fts").to_list()


def test_text_search_looks_in_the_indexed_columns(db):
    rows = [{"id": 0, "file": "hr.pdf", "text": "parking"}, {"id": 1, "file": "a.pdf", "text": "the hr team"}]
    table = db.create_table("t", data=rows)
    table.create_fts_index("text")
    assert ids(table.search("hr", query_type="fts")) == [1]
    table.create_fts_index("file")
    assert sorted(ids(table.search("hr", query_type="fts"))) == [0, 1]
    assert ids(table.search("hr", query_type="fts", fts_columns="file")) == [0]


def test_an_index_made_on_an_empty_table_applies_to_later_rows(db):
    table = db.create_table("t", schema=pa.schema([("id", pa.int64()), ("text", pa.string())]))
    table.create_fts_index("text", stem=False)
    table.add([{"id": 0, "text": "refunds"}])
    table.optimize()
    assert ids(table.search("refund", query_type="fts")) == []
    assert ids(table.search("refunds", query_type="fts")) == [0]


def test_a_repeated_query_word_counts_twice(table):
    table.create_fts_index("text")
    once, twice = (table.search(q, query_type="fts").to_list()[0]["_score"] for q in ("cat", "cat cat"))
    assert twice == pytest.approx(2 * once, rel=1e-3)


def test_hybrid_search(table):
    table.create_fts_index("text")
    query = table.search(query_type="hybrid").vector([1.0, 1.0]).text("red").limit(3)
    rows = query.to_list()
    assert {row["id"] for row in rows} == {0, 1, 2}
    assert rows[0]["id"] == 0  # second by vector and first by text
    assert rows[0]["_relevance_score"] == pytest.approx(1 / 62 + 1 / 61, rel=1e-3)
    assert "_distance" not in rows[0] and "_score" not in rows[0]
    assert ids(table.search(query_type="hybrid").vector([1.0, 1.0]).text("red").where("id = 2")) == [2]


def test_add_fills_missing_columns_with_null(table):
    table.add([{"id": 9, "vector": [1, 2]}])
    [row] = table.search().where("id = 9").to_list()
    assert row == {"id": 9, "text": None, "vector": [1.0, 2.0], "tag": None, "x": None, "ok": None}
    assert table.count_rows("tag IS NULL") == 1


def test_overwrite(db, table):
    table.add(ROWS[:1], mode="overwrite")
    assert table.count_rows() == 1
    assert db.create_table("t", data=[{"other": 1}], mode="overwrite").schema.names == ["other"]


def test_delete(table):
    assert table.delete("id < 2").num_deleted_rows == 2
    assert table.delete("id = 99").num_deleted_rows == 0
    assert ids(table.search([0.0, 1.0]).limit(5)) == [2, 3, 4]


def test_search_is_the_same_before_and_after_optimize(table):
    before = table.search([1.0, 1.0]).where("id != 0").to_list()
    table.optimize()
    assert table.search([1.0, 1.0]).where("id != 0").to_list() == before


def test_tables_persist_and_reopen(module, db, table, tmp_path):
    del table
    again = module.connect(str(tmp_path / "db"))
    assert list(again.table_names()) == ["t"]
    assert again.open_table("t").count_rows() == 5
    assert again["t"].name == "t"


def test_several_users_of_one_table_see_each_others_rows(db, table):
    db.open_table("t").add([{"id": 9, "vector": [1, 2]}])
    assert db.open_table("t").count_rows() == 6


def test_a_table_works_from_several_threads(table):
    found = []
    work = lambda: found.extend(ids(table.search([1.0, 1.0]).limit(1))[0] for _ in range(20))
    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found == [1] * 80


def test_create_from_schema_then_add(db):
    schema = pa.schema([pa.field("id", pa.int64()), pa.field("vector", pa.list_(pa.float32(), 3))])
    table = db.create_table("empty", schema=schema)
    assert table.count_rows() == 0
    assert table.search([0.0, 0.0, 0.0]).to_list() == []
    table.add([{"id": 1, "vector": [1, 2, 3]}])
    assert ids(table.search([0.0, 0.0, 0.0])) == [1]


def test_create_from_pandas(db):
    pandas = pytest.importorskip("pandas")
    numpy = pytest.importorskip("numpy")
    table = db.create_table("p", data=pandas.DataFrame({"id": [1, 2], "vector": [numpy.zeros(3), numpy.ones(3)]}))
    frame = table.search([1.0, 1.0, 1.0]).limit(1).to_pandas()
    assert list(frame["id"]) == [2]


def test_drop_table(db, table):
    db.drop_table("t")
    assert list(db.table_names()) == []
    db.drop_table("t", ignore_missing=True)


def test_mistakes_raise_value_error(db, table):
    mistakes = [
        lambda: db.create_table("t", data=ROWS),
        lambda: db.create_table("new"),
        lambda: db.create_table("new", data=[]),
        lambda: db.create_table("a/b", data=ROWS),
        lambda: db.create_table("new", data=[{"vector": [1.0, 2.0]}, {"vector": [1.0]}]),
        lambda: db.open_table("missing"),
        lambda: db.drop_table("missing"),
        lambda: table.search([1.0]).to_list(),
        lambda: table.search([1.0, 1.0]).limit(0),
        lambda: table.search([1.0, 1.0]).where("nope = 1").to_list(),
        lambda: table.search().where("id ==== 1").to_list(),
        lambda: table.search([1.0, float("nan")]).to_list(),
        lambda: table.search("red", query_type="vector").to_list(),
        lambda: table.add([{"id": 1, "vector": [1.0, 2.0, 3.0]}]),
        lambda: table.add([{"id": 1, "unknown": 2}]),
    ]
    for number, mistake in enumerate(mistakes):
        with pytest.raises(ValueError):
            mistake()
            pytest.fail(f"mistake {number} went unnoticed")
    assert table.count_rows() == 5


def test_exist_ok_opens_the_existing_table(db, table):
    assert db.create_table("t", schema=table.schema, exist_ok=True).count_rows() == 5


def test_several_vectors_at_once(table):
    found = table.search([[1.0, 1.0], [6.0, 1.0]]).where("id > 0").limit(2).to_arrow()
    assert found.column_names[0] == "query_index" and found.schema.field(0).type == pa.int32()
    assert found.select(["query_index", "id"]).to_pylist() == [
        {"query_index": 0, "id": 1},
        {"query_index": 0, "id": 2},
        {"query_index": 1, "id": 4},
        {"query_index": 1, "id": 3},
    ]


@pytest.mark.parametrize(
    "bounds, expected", [((0.0, 2.25), [1, 0]), ((1.0, None), [0, 2, 3, 4]), ((None, 9.0), [1, 0, 2]), ((2, 2), [])]
)
def test_distance_range_includes_its_start_only(table, bounds, expected):
    assert ids(table.search([1.0, 1.0]).distance_range(*bounds).limit(5)) == expected


def test_distance_range_looks_past_the_limit(db):
    table = db.create_table("many", data=[{"id": i, "vector": [float(i), 0.0]} for i in range(500)])
    assert ids(table.search([0.0, 0.0]).distance_range(200.0**2, None).limit(3)) == [200, 201, 202]


def test_select_renames(table):
    [row] = table.search([1.0, 1.0]).select({"key": "id", "label": "tag"}).limit(1).to_list()
    assert row == {"key": 1, "label": "a", "_distance": 0.0}


def test_to_batches(table):
    batches = table.search([1.0, 1.0]).limit(5).to_batches(2)
    assert isinstance(batches, pa.RecordBatchReader)
    assert batches.read_all().column("id").to_pylist() == [1, 0, 2, 3, 4]


BAD = [
    {"id": 0, "vector": [1.0, 2.0]},
    {"id": 1, "vector": [3.0]},
    {"id": 2, "vector": [float("nan"), 4.0]},
    {"id": 3, "vector": [5.0, 6.0]},
]


@pytest.mark.parametrize(
    "how, expected",
    [
        ("drop", [[1.0, 2.0], [5.0, 6.0]]),
        ("fill", [[1.0, 2.0], [3.0, 9.0], [9.0, 4.0], [5.0, 6.0]]),
        ("null", [[1.0, 2.0], None, None, [5.0, 6.0]]),
    ],
)
def test_bad_vectors(db, how, expected):
    table = db.create_table("bad", data=BAD, on_bad_vectors=how, fill_value=9.0)
    assert table.to_arrow().column("vector").to_pylist() == expected
    table.add(BAD, on_bad_vectors=how, fill_value=9.0)
    assert table.to_arrow().column("vector").to_pylist() == expected * 2


def test_bad_vectors_are_refused_by_default(db):
    with pytest.raises(Exception):
        db.create_table("bad", data=BAD)


def test_table_names_by_page(db):
    for name in ("c", "a", "b"):
        db.create_table(name, data=ROWS)
    assert list(db.table_names(limit=2)) == ["a", "b"]
    assert list(db.table_names(page_token="b", limit=2)) == ["c"]


def test_index_calls_of_existing_code(table):
    table.create_scalar_index("tag")
    table.create_fts_index("text", use_tantivy=False, with_position=True)
    table.wait_for_index(["tag_idx", "text_idx"])
    assert {"tag_idx", "text_idx"} <= {index.name for index in table.list_indices()}
    table.optimize(cleanup_older_than=datetime.timedelta(days=1))
    assert ids(table.search([1.0, 1.0]).where("tag = 'a'").limit(1)) == [1]
    with pytest.raises(ValueError):
        table.create_scalar_index("missing")


def test_create_index_with_a_config(module, db):
    index = importlib.import_module(f"{module.__name__}.index")
    rows = [{"id": i, "text": f"word{i}", "vector": [float(i % 17), float(i % 23)]} for i in range(400)]
    table = db.create_table("configured", data=rows)
    table.create_index("vector", config=index.IvfFlat(distance_type="cosine", num_partitions=1))
    table.create_index("id", config=index.BTree())
    table.create_index("text", config=index.FTS(with_position=False))
    assert ids(table.search("word7", query_type="fts")) == [7]
    assert table.search([1.0, 1.0]).metric("cosine").limit(1).to_list()[0]["_distance"] == pytest.approx(0, abs=1e-6)


def test_pydantic_models(module, db):
    from typing import Optional

    models = importlib.import_module(f"{module.__name__}.pydantic")

    class Passage(models.LanceModel):
        id: int
        text: str
        note: Optional[str] = None
        score: float = 0.5
        ok: bool = True
        vector: models.Vector(2)

    assert Passage.to_arrow_schema() == pa.schema(
        [
            pa.field("id", pa.int64(), False),
            pa.field("text", pa.string(), False),
            pa.field("note", pa.string(), True),
            pa.field("score", pa.float64(), False),
            pa.field("ok", pa.bool_(), False),
            pa.field("vector", pa.list_(pa.float32(), 2), True),
        ]
    )
    table = db.create_table("passages", schema=Passage)
    table.add([Passage(id=1, text="tea", vector=[1.0, 2.0]), Passage(id=2, text="ink", note="n", vector=[5.0, 2.0])])
    [found] = table.search([5.0, 2.0]).limit(1).to_pydantic(Passage)
    assert isinstance(found, Passage) and (found.id, found.note, list(found.vector)) == (2, "n", [5.0, 2.0])
    with pytest.raises(ValueError):
        Passage(id=1, text="tea", vector=[1.0])


def test_async(module, tmp_path):
    async def run():
        db = await module.connect_async(tmp_path / "async")
        table = await db.create_table("t", data=ROWS)
        assert await db.table_names() == ["t"] and await table.count_rows("ok") == 2
        await table.create_index("text", config=importlib.import_module(f"{module.__name__}.index").FTS())

        async def ids(query):
            return [row["id"] for row in await query.to_list()]

        assert await ids(table.query().where("id > 1").where("ok")) == [3]
        assert await ids(table.query().nearest_to([1.0, 1.0]).limit(2)) == [1, 0]
        assert await ids(table.vector_search([1.0, 1.0]).distance_range(1.0, 3.0)) == [0, 2]
        assert sorted(await ids(table.query().nearest_to_text("fish"))) == [0, 1]
        hybrid = table.query().nearest_to([1.0, 1.0]).nearest_to_text("blue").limit(1)
        assert await ids(hybrid) == [1]
        query = importlib.import_module(f"{module.__name__}.query").MatchQuery("fisk", "text", fuzziness=1)
        assert sorted(await ids(table.query().nearest_to_text(query))) == [0, 1]
        assert await ids(await table.search("red fish", query_type="fts", operator="AND")) == [0]
        assert await ids((await table.search([6.0, 1.0])).limit(1)) == [4]
        assert (await table.query().select({"key": "id"}).limit(1).to_arrow()).column_names == ["key"]
        many = await asyncio.gather(*(ids(table.vector_search(row["vector"]).limit(1)) for row in ROWS))
        assert many == [[row["id"]] for row in ROWS]
        await table.delete("id = 0")
        assert (await (await db.open_table("t")).to_arrow()).num_rows == 4
        await db.drop_table("t")
        assert await db.table_names() == []

    asyncio.run(run())


def test_columns_keep_their_types(db):
    day, moment = datetime.date(2026, 3, 1), datetime.datetime(2026, 3, 1, 12, 30)
    schema = pa.schema(
        [
            ("id", pa.int32()),
            ("half", pa.float32()),
            ("day", pa.date32()),
            ("at", pa.timestamp("us")),
            ("zoned", pa.timestamp("ms", "UTC")),
            ("took", pa.duration("us")),
            ("price", pa.decimal128(10, 2)),
            ("blob", pa.binary()),
            ("hash", pa.binary(2)),
            ("tags", pa.list_(pa.string())),
            ("box", pa.list_(pa.field("item", pa.bool_()), 2)),
            ("meta", pa.struct([("page", pa.int64()), ("where", pa.struct([("file", pa.string())]))])),
            ("parts", pa.list_(pa.struct([("name", pa.string()), ("at", pa.date32())]))),
        ]
    )
    full = {
        "id": 1,
        "half": 0.5,
        "day": day,
        "at": moment,
        "zoned": moment.replace(tzinfo=datetime.timezone.utc),
        "took": datetime.timedelta(seconds=3),
        "price": decimal.Decimal("12.34"),
        "blob": b"\xff\x00",
        "hash": b"ab",
        "tags": ["a", None, ""],
        "box": [True, False],
        "meta": {"page": 3, "where": {"file": "a.pdf"}},
        "parts": [{"name": "x", "at": day}, None],
    }
    empty = {name: None for name in schema.names} | {"id": 2}
    rows = pa.Table.from_pylist([full, empty], schema=schema)
    table = db.create_table("t", data=rows)
    for _ in range(2):
        assert table.schema == schema
        assert table.to_arrow() == rows
        assert ids(table.search().where("meta.where.file = 'a.pdf' AND half = 0.5")) == [1]
        assert ids(table.search().where("meta IS NULL AND tags IS NULL AND at IS NULL")) == [2]
        table.optimize()


def test_a_struct_may_leave_fields_out_but_not_add_any(module, db):
    table = db.create_table("t", data=[{"id": 1, "meta": {"page": 3, "file": "a"}}])
    table.add([{"id": 2, "meta": {"file": "b"}}, {"id": 3}])
    assert [row["meta"] for row in table.to_arrow().to_pylist()] == [
        {"page": 3, "file": "a"},
        {"page": None, "file": "b"},
        None,
    ]
    assert ids(table.search().where("meta.page IS NULL")) == [2, 3]
    with pytest.raises(Exception, match="(?i)extra|does not exist|not"):
        table.add([{"id": 4, "meta": {"nope": 1}}])
    assert table.count_rows() == 3


def test_parts_of_a_struct_can_be_selected(db):
    table = db.create_table("t", data=[{"id": 1, "meta": {"page": 3, "where": {"file": "a"}}}])
    assert table.search().select(["meta"]).to_list()[0]["meta"] == {"page": 3, "where": {"file": "a"}}
    assert table.search().select(["meta.page"]).to_list()[0]["meta.page"] == 3
    assert table.search().select(["meta.where"]).to_list()[0]["meta.where"] == {"file": "a"}


def test_a_list_of_numbers_is_a_vector_if_its_name_says_so(db):
    table = db.create_table("t", data=[{"vector": [1.5, 2.0], "sizes": [1, 2]}, {"vector": [3.0, 4.5], "sizes": [3, 4]}])
    assert table.schema.field("vector").type == pa.list_(pa.float32(), 2)
    assert table.schema.field("sizes").type == pa.list_(pa.int64())


def test_a_model_with_dates_lists_and_another_model(module, db):
    pytest.importorskip("pydantic")
    models = importlib.import_module(f"{module.__name__}.pydantic")

    class Author(models.LanceModel):
        name: str
        born: datetime.date | None = None

    class Post(models.LanceModel):
        at: datetime.datetime
        tags: list[str]
        author: Author
        others: list[Author]
        raw: bytes
        vector: models.Vector(2)

    ada = Author(name="Ada", born=datetime.date(1815, 12, 10))
    post = Post(
        at=datetime.datetime(2026, 1, 1), tags=["a"], author=ada, others=[ada, Author(name="B")], raw=b"\xff", vector=[1, 2]
    )
    table = db.create_table("t", schema=Post)
    assert table.schema.field("author").type == pa.struct(
        [pa.field("name", pa.string(), False), pa.field("born", pa.date32(), True)]
    )
    table.add([post])
    assert table.search([1.0, 2.0]).limit(1).to_pydantic(Post) == [post]


def test_vectors_of_bytes_compare_by_hamming_distance(db):
    kind = pa.list_(pa.uint8(), 2)
    table = db.create_table("t", data=pa.table({"id": [0, 1, 2], "hash": pa.array([[0, 0], [255, 0], [1, 0]], kind)}))
    assert table.schema.field("hash").type == kind
    for query in (table.search([0, 0]), table.search([0, 0]).metric("hamming")):
        rows = query.limit(3).to_list()
        assert [(row["id"], row["hash"], row["_distance"]) for row in rows] == [(0, [0, 0], 0.0), (2, [1, 0], 1.0), (1, [255, 0], 8.0)]
    table.add([{"id": 3, "hash": [3, 0]}])
    assert ids(table.search([3, 0]).limit(1)) == [3]
    for refused in (
        lambda: table.add([{"id": 4, "hash": [256, 0]}]),
        lambda: table.add([{"id": 4, "hash": [-1, 0]}]),
        lambda: table.search([300, 0]).to_list(),
        lambda: table.search([0, 0, 0]).to_list(),
        lambda: table.search([0, 0]).metric("l2").to_list(),
        lambda: table.search([0, 0]).metric("cosine").to_list(),
    ):
        with pytest.raises(Exception):
            refused()
    assert table.count_rows() == 4


def test_floats_do_not_compare_by_hamming_distance(table):
    with pytest.raises(Exception):
        table.search([0.0, 0.0]).metric("hamming").to_list()


@pytest.mark.parametrize("vector, stored", [([0, 255], pa.uint8()), ([0, 256], pa.float32()), ([-1, 0], pa.float32()), ([0.0, 1.0], pa.float32())])
def test_whole_numbers_that_fit_a_byte_are_a_vector_of_bytes(db, vector, stored):
    table = db.create_table("t", data=[{"vector": vector}])
    assert table.schema.field("vector").type == pa.list_(stored, 2)
    assert table.to_arrow().to_pylist() == [{"vector": vector}]


def test_a_model_with_a_vector_of_bytes(module, db):
    pytest.importorskip("pydantic")
    models = importlib.import_module(f"{module.__name__}.pydantic")

    class Picture(models.LanceModel):
        id: int
        hash: models.Vector(2, value_type=pa.uint8())

    table = db.create_table("t", schema=Picture)
    table.add([Picture(id=1, hash=[7, 0]), Picture(id=2, hash=[0, 0])])
    assert table.schema.field("hash").type == pa.list_(pa.uint8(), 2)
    assert table.search([0, 0]).limit(1).to_pydantic(Picture)[0].id == 2
