"""Side-by-side parity tests against LanceDB 0.42.1 for postfiltering, async hybrid, and rerankers."""

import asyncio
import importlib

import pyarrow as pa
import pytest

import arterydb

ROWS = [
    {"id": 0, "text": "red fish", "vector": [0.0, 1.0], "tag": "b"},
    {"id": 1, "text": "blue fish", "vector": [1.0, 1.0], "tag": "a"},
    {"id": 2, "text": "red dog", "vector": [2.5, 1.0], "tag": "b"},
    {"id": 3, "text": "cat", "vector": [4.0, 1.0], "tag": "a"},
    {"id": 4, "text": "bird nest", "vector": [6.0, 1.0], "tag": "b"},
]


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture
def table(module, tmp_path):
    index = importlib.import_module(f"{module.__name__}.index")
    t = module.connect(tmp_path / "db").create_table("t", data=ROWS)
    t.create_index("text", config=index.FTS())
    return t


@pytest.fixture
def pair(tmp_path):
    lancedb = pytest.importorskip("lancedb")
    lt = lancedb.connect(tmp_path / "l").create_table("t", data=ROWS)
    lt.create_index("text", config=lancedb.index.FTS())
    at = arterydb.connect(tmp_path / "a").create_table("t", data=ROWS)
    at.create_index("text", config=importlib.import_module("arterydb.index").FTS())
    return lt, at


def _ids(result: pa.Table) -> list[int]:
    return result["id"].to_pylist()


def _by_id(result: pa.Table) -> dict[int, dict]:
    return {row["id"]: row for row in result.to_pylist()}


def test_postfilter_vector_fts_and_order_independence(table):
    # Vector: raw top-2 for [0.0, 1.0] are ids [0, 1].
    assert _ids(table.search([0.0, 1.0]).where("id = 4", prefilter=False).limit(2).to_arrow()) == []
    assert _ids(table.search([0.0, 1.0]).limit(2).where("id = 4", prefilter=False).to_arrow()) == []
    assert _ids(table.search([0.0, 1.0]).where("id >= 1", prefilter=False).limit(2).to_arrow()) == [1]
    assert _ids(table.search([0.0, 1.0]).where("id >= 1", prefilter=True).limit(2).to_arrow()) == [1, 2]
    assert _ids(table.search([0.0, 1.0]).where("id >= 1", prefilter=False).where("id <= 4").limit(2).to_arrow()) == [1]
    assert (
        _ids(table.search([0.0, 1.0]).where("id >= 1", prefilter=False).where("id <= 4", prefilter=True).limit(2).to_arrow())
        == [1, 2]
    )
    assert _ids(table.search([0.0, 1.0]).where("id >= 1").where("id <= 4", prefilter=False).limit(2).to_arrow()) == [1]

    # FTS: "red" matches ids 0 and 2.
    assert _ids(table.search("red", query_type="fts").where("id = 3", prefilter=False).limit(2).to_arrow()) == []
    assert _ids(table.search("red", query_type="fts").limit(1).where("id = 2", prefilter=False).to_arrow()) in ([], [2])


def test_postfilter_hybrid_zero_and_partial(pair):
    lt, at = pair
    # Zero match outside raw top-2 fused hits.
    l_zero = lt.search(query_type="hybrid").vector([0.0, 1.0]).text("red").where("id = 4", prefilter=False).limit(2).to_arrow()
    a_zero = at.search(query_type="hybrid").vector([0.0, 1.0]).text("red").where("id = 4", prefilter=False).limit(2).to_arrow()
    assert _ids(a_zero) == _ids(l_zero) == []

    # Partial match on ArteryDB keeps only matching rows from the fused top-2 (and matches prefilter distinction).
    a_part = at.search(query_type="hybrid").vector([0.0, 1.0]).text("red").where("id >= 1", prefilter=False).limit(2).to_arrow()
    a_pre = at.search(query_type="hybrid").vector([0.0, 1.0]).text("red").where("id >= 1", prefilter=True).limit(2).to_arrow()
    assert _ids(a_part) == [2]
    assert len(a_pre) == 2 and all(i >= 1 for i in _ids(a_pre))

    # Postfilter works in either call order with limit().
    a_flip = at.search(query_type="hybrid").vector([0.0, 1.0]).text("red").limit(2).where("id >= 1", prefilter=False).to_arrow()
    assert _ids(a_flip) == _ids(a_part)

    # Postfilter combined with return_score="all".
    l_rrf = importlib.import_module("lancedb.rerankers").RRFReranker(return_score="all")
    a_rrf = importlib.import_module("arterydb.rerankers").RRFReranker(return_score="all")
    a_all = (
        at.search(query_type="hybrid")
        .vector([0.0, 1.0])
        .text("red")
        .where("id >= 1", prefilter=False)
        .limit(2)
        .ef(2)
        .rerank(a_rrf)
        .to_arrow()
    )
    assert set(a_all.column_names) >= {"id", "_rowid", "_distance", "_score", "_relevance_score"}
    assert all(i >= 1 for i in _ids(a_all))
    l_all = (
        lt.search(query_type="hybrid")
        .vector([0.0, 1.0])
        .text("red")
        .where("id >= 1", prefilter=False)
        .limit(2)
        .rerank(l_rrf)
        .to_arrow()
    )
    assert set(l_all.column_names) == set(a_all.column_names)


def test_fast_search_bypass_vector_index_and_to_df(module, table):
    df = table.search([1.0, 1.0]).bypass_vector_index().limit(2).to_df()
    assert list(df["id"]) == [1, 0]
    fast = _ids(table.search([1.0, 1.0]).fast_search().limit(2).to_arrow())
    # LanceDB skips unindexed rows on fast_search(); ArteryDB treats it as a no-op.
    assert fast == ([1, 0] if module.__name__ == "arterydb" else [])


def test_async_postfilter_hybrid_and_noops(module, tmp_path):
    async def run():
        db = await module.connect_async(tmp_path / "async")
        table = await db.create_table("t", data=ROWS)
        index = importlib.import_module(f"{module.__name__}.index")
        await table.create_index("text", config=index.FTS())

        # Postfilter on AsyncQuery (both orders relative to where()).
        assert _ids(await table.query().nearest_to([0.0, 1.0]).where("id = 4").postfilter().limit(2).to_arrow()) == []
        assert _ids(await table.query().nearest_to([0.0, 1.0]).postfilter().where("id >= 1").limit(2).to_arrow()) == [1]

        # fast_search / bypass_vector_index on AsyncQuery.
        assert _ids(await table.query().nearest_to([1.0, 1.0]).bypass_vector_index().limit(2).to_arrow()) == [1, 0]
        fast = _ids(await table.query().nearest_to([1.0, 1.0]).fast_search().limit(2).to_arrow())
        assert fast == ([1, 0] if module.__name__ == "arterydb" else [])

        # AsyncTable.search(query_type="hybrid") contracts.
        hybrid = await table.search(query_type="hybrid")
        assert hybrid is not None
        with pytest.raises(ValueError, match="no registered embedding function"):
            await table.search("red", query_type="hybrid")
        with pytest.raises(ValueError, match="Hybrid search requires a text query"):
            await table.search([1.0, 1.0], query_type="hybrid")

        if module.__name__ == "arterydb":
            q = await table.search(query_type="hybrid")
            rows = await q.vector([2.5, 1.0]).text("red").limit(2).rerank().to_list()
            assert [r["id"] for r in rows] == [2, 0]
            all_rows = await (
                (await table.search(query_type="hybrid"))
                .vector([2.5, 1.0])
                .text("red")
                .limit(3)
                .rerank(importlib.import_module("arterydb.rerankers").RRFReranker(return_score="all"))
                .to_arrow()
            )
            assert set(all_rows.column_names) >= {"id", "_rowid", "_distance", "_score", "_relevance_score"}

    asyncio.run(run())


def test_rrf_and_linear_return_score_all_query_parity(pair):
    lt, at = pair
    l_rerankers = importlib.import_module("lancedb.rerankers")
    a_rerankers = importlib.import_module("arterydb.rerankers")

    # RRF return_score="all"
    l_rrf = (
        lt.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .limit(4)
        .rerank(l_rerankers.RRFReranker(K=60, return_score="all"))
        .to_arrow()
    )
    a_rrf = (
        at.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .limit(4)
        .rerank(a_rerankers.RRFReranker(K=60, return_score="all"))
        .to_arrow()
    )
    assert set(a_rrf.column_names) == set(l_rrf.column_names)
    for col in ("_distance", "_score", "_relevance_score"):
        assert a_rrf.schema.field(col).type == pa.float32()
    assert a_rrf.schema.field("_distance").nullable and a_rrf.schema.field("_score").nullable
    assert _ids(a_rrf) == _ids(l_rrf)
    l_map, a_map = _by_id(l_rrf), _by_id(a_rrf)
    for row_id in l_map:
        assert a_map[row_id]["_distance"] == pytest.approx(l_map[row_id]["_distance"], abs=1e-5)
        assert a_map[row_id]["_score"] == pytest.approx(l_map[row_id]["_score"], abs=1e-5)
        assert a_map[row_id]["_relevance_score"] == pytest.approx(l_map[row_id]["_relevance_score"], abs=1e-6)
    assert a_map[1]["_score"] is None and a_map[3]["_score"] is None

    # select(["id"]) preserves return_score="all" columns.
    a_sel = (
        at.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .select(["id"])
        .limit(4)
        .rerank(a_rerankers.RRFReranker(K=60, return_score="all"))
        .to_arrow()
    )
    assert set(a_sel.column_names) == {"id", "_rowid", "_distance", "_score", "_relevance_score"}

    # LinearCombinationReranker return_score="all" (fill=1.0 native, ef=limit to match LanceDB leg size).
    l_lin = (
        lt.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .limit(4)
        .rerank(l_rerankers.LinearCombinationReranker(weight=0.7, fill=1.0, return_score="all"))
        .to_arrow()
    )
    a_lin = (
        at.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .limit(4)
        .ef(4)
        .rerank(a_rerankers.LinearCombinationReranker(weight=0.7, fill=1.0, return_score="all"))
        .to_arrow()
    )
    assert set(a_lin.column_names) == set(l_lin.column_names)
    assert _ids(a_lin) == _ids(l_lin)
    l_map, a_map = _by_id(l_lin), _by_id(a_lin)
    for row_id in l_map:
        assert a_map[row_id]["_distance"] == pytest.approx(l_map[row_id]["_distance"], abs=1e-5)
        assert a_map[row_id]["_score"] == pytest.approx(l_map[row_id]["_score"], abs=1e-5)
        assert a_map[row_id]["_relevance_score"] == pytest.approx(l_map[row_id]["_relevance_score"], abs=1e-6)

    # LinearCombinationReranker with fill != 1.0 routes through Python and matches LanceDB exactly.
    l_fill = (
        lt.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .limit(4)
        .rerank(l_rerankers.LinearCombinationReranker(weight=0.7, fill=0.5, return_score="all"))
        .to_arrow()
    )
    a_fill = (
        at.search(query_type="hybrid")
        .vector([2.5, 1.0])
        .text("red")
        .limit(4)
        .ef(4)
        .rerank(a_rerankers.LinearCombinationReranker(weight=0.7, fill=0.5, return_score="all"))
        .to_arrow()
    )
    assert _ids(a_fill) == _ids(l_fill)
    l_map, a_map = _by_id(l_fill), _by_id(a_fill)
    for row_id in l_map:
        assert a_map[row_id]["_relevance_score"] == pytest.approx(l_map[row_id]["_relevance_score"], abs=1e-6)
        assert a_map[row_id]["_score"] == pytest.approx(l_map[row_id]["_score"], abs=1e-5)


def test_rerankers_direct_rerank_hybrid_parity():
    l_rerankers = importlib.import_module("lancedb.rerankers")
    a_rerankers = importlib.import_module("arterydb.rerankers")
    assert not hasattr(a_rerankers.Reranker, "normalize_scores")

    vt = pa.table({"id": [0, 1], "_rowid": pa.array([0, 1], pa.uint64()), "_distance": pa.array([0.0, 2.0], pa.float32())})
    ft = pa.table({"id": [1, 2], "_rowid": pa.array([1, 2], pa.uint64()), "_score": pa.array([4.0, 1.0], pa.float32())})

    for cls, kwargs in (
        (a_rerankers.RRFReranker, {"K": 10, "return_score": "relevance"}),
        (a_rerankers.RRFReranker, {"K": 10, "return_score": "all"}),
        (a_rerankers.LinearCombinationReranker, {"weight": 0.7, "fill": 1.0, "return_score": "relevance"}),
        (a_rerankers.LinearCombinationReranker, {"weight": 0.7, "fill": 1.0, "return_score": "all"}),
        (a_rerankers.LinearCombinationReranker, {"weight": 0.7, "fill": 0.5, "return_score": "all"}),
    ):
        l_cls = getattr(l_rerankers, cls.__name__)
        l_res = l_cls(**kwargs).rerank_hybrid("q", vt, ft)
        a_res = cls(**kwargs).rerank_hybrid("q", vt, ft)
        assert set(a_res.column_names) == set(l_res.column_names)
        assert _ids(a_res) == _ids(l_res)
        l_map, a_map = _by_id(l_res), _by_id(a_res)
        for row_id in l_map:
            assert a_map[row_id]["_relevance_score"] == pytest.approx(l_map[row_id]["_relevance_score"], abs=1e-6)
            if kwargs["return_score"] == "all":
                assert a_map[row_id]["_distance"] == pytest.approx(l_map[row_id]["_distance"], abs=1e-6)
                assert a_map[row_id]["_score"] == pytest.approx(l_map[row_id]["_score"], abs=1e-6)

    # One-leg-empty cases for LinearCombinationReranker.
    for v_in, f_in in ((vt.slice(0, 0), ft), (vt, ft.slice(0, 0)), (vt.slice(0, 0), ft.slice(0, 0))):
        l_res = l_rerankers.LinearCombinationReranker(weight=0.7, fill=1.0, return_score="all").rerank_hybrid("q", v_in, f_in)
        a_res = a_rerankers.LinearCombinationReranker(weight=0.7, fill=1.0, return_score="all").rerank_hybrid("q", v_in, f_in)
        assert set(a_res.column_names) == set(l_res.column_names)
        assert _ids(a_res) == _ids(l_res)

    # Missing _rowid raises ValueError; invalid params raise ValueError.
    no_rid = vt.drop_columns(["_rowid"])
    with pytest.raises(ValueError, match="_rowid"):
        a_rerankers.RRFReranker().rerank_hybrid("q", no_rid, ft)
    with pytest.raises(ValueError):
        a_rerankers.RRFReranker(K=0)
    with pytest.raises(ValueError):
        a_rerankers.LinearCombinationReranker(weight=1.5)
    with pytest.raises(ValueError):
        a_rerankers.LinearCombinationReranker(return_score="bad")


def test_custom_reranker_and_lancedb_reranker_interop(pair):
    lt, at = pair
    l_rerankers = importlib.import_module("lancedb.rerankers")
    a_rerankers = importlib.import_module("arterydb.rerankers")

    def make_custom(base, return_score="relevance"):
        class Custom(base):
            def __init__(self):
                super().__init__(return_score=return_score)
                self.seen_queries = []

            def rerank_hybrid(self, query, vector_results, fts_results):
                self.seen_queries.append(("hybrid", query))
                combined = self.merge_results(vector_results, fts_results)
                # Prefer rows whose text contains "cat" or "blue", otherwise preserve order.
                scores = [
                    10.0 if ("cat" in t or "blue" in t) else float(i)
                    for i, t in enumerate(combined["text"].to_pylist())
                ]
                combined = combined.append_column("_relevance_score", pa.array(scores, type=pa.float32()))
                combined = combined.sort_by([("_relevance_score", "descending")])
                return self._keep_relevance_score(combined)

            def rerank_vector(self, query, vector_results):
                self.seen_queries.append(("vector", query))
                scores = [float(r) for r in vector_results["id"].to_pylist()]
                out = vector_results.append_column("_relevance_score", pa.array(scores, type=pa.float32()))
                return out.sort_by([("_relevance_score", "descending")])

            def rerank_fts(self, query, fts_results):
                self.seen_queries.append(("fts", query))
                scores = [float(r) for r in fts_results["id"].to_pylist()]
                out = fts_results.append_column("_relevance_score", pa.array(scores, type=pa.float32()))
                return out.sort_by([("_relevance_score", "descending")])

        return Custom()

    # Hybrid with custom subclass on ArteryDB.
    custom = make_custom(a_rerankers.Reranker, return_score="all")
    res = at.search(query_type="hybrid").vector([0.0, 1.0]).text("red").limit(4).rerank(custom).to_arrow()
    assert custom.seen_queries == [("hybrid", "red")]
    assert set(res.column_names) >= {"id", "_rowid", "_distance", "_score", "_relevance_score"}
    assert set(_ids(res)[:2]) == {1, 3}
    assert _by_id(res)[3]["_score"] is None

    # Hybrid with custom subclass + postfilter + select (top-2 after custom reranking are ids {1, 3}).
    pf_miss = (
        at.search(query_type="hybrid")
        .vector([0.0, 1.0])
        .text("red")
        .where("id = 0", prefilter=False)
        .select(["id"])
        .limit(2)
        .rerank(make_custom(a_rerankers.Reranker, return_score="relevance"))
        .to_arrow()
    )
    assert set(pf_miss.column_names) == {"id", "_relevance_score"}
    assert _ids(pf_miss) == []

    pf_hit = (
        at.search(query_type="hybrid")
        .vector([0.0, 1.0])
        .text("red")
        .where("id = 1", prefilter=False)
        .select(["id"])
        .limit(2)
        .rerank(make_custom(a_rerankers.Reranker, return_score="relevance"))
        .to_arrow()
    )
    assert set(pf_hit.column_names) == {"id", "_relevance_score"}
    assert _ids(pf_hit) == [1]

    # Real lancedb.rerankers.RRFReranker instance passed directly into ArteryDB.
    l_rrf = l_rerankers.RRFReranker(K=10, return_score="all")
    l_res = lt.search(query_type="hybrid").vector([2.5, 1.0]).text("red").limit(4).rerank(l_rrf).to_arrow()
    a_res = at.search(query_type="hybrid").vector([2.5, 1.0]).text("red").limit(4).rerank(l_rrf).to_arrow()
    assert set(a_res.column_names) == set(l_res.column_names)
    assert _ids(a_res) == _ids(l_res)
    l_map, a_map = _by_id(l_res), _by_id(a_res)
    for row_id in l_map:
        assert a_map[row_id]["_relevance_score"] == pytest.approx(l_map[row_id]["_relevance_score"], abs=1e-6)

    # Vector-only requires query_string on both LanceDB and ArteryDB.
    for target, base in ((lt, l_rerankers.Reranker), (at, a_rerankers.Reranker)):
        with pytest.raises(ValueError, match="not a string"):
            target.search([0.0, 1.0]).limit(3).rerank(make_custom(base)).to_list()
        vc = make_custom(base)
        vr = target.search([0.0, 1.0]).limit(3).rerank(vc, query_string="hello").to_arrow()
        assert vc.seen_queries == [("vector", "hello")]
        assert _ids(vr) == [2, 1, 0]
        assert "_relevance_score" in vr.column_names

        fc = make_custom(base)
        fr = target.search("red", query_type="fts").limit(2).rerank(fc).to_arrow()
        assert fc.seen_queries == [("fts", "red")]
        assert _ids(fr) == [2, 0]
        assert "_relevance_score" in fr.column_names

    # Base Reranker unimplemented vector/fts methods raise NotImplementedError.
    with pytest.raises(NotImplementedError, match="rerank_vector"):
        a_rerankers.RRFReranker().rerank_vector("q", pa.table({"id": [1]}))
    with pytest.raises(NotImplementedError, match="rerank_fts"):
        a_rerankers.RRFReranker().rerank_fts("q", pa.table({"id": [1]}))

    # Non-reranker object refused immediately.
    with pytest.raises(TypeError):
        at.search(query_type="hybrid").rerank(object())
