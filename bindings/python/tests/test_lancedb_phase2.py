"""Wave 2 LanceDB 0.42.1 parity tests: index_stats, order_by, CombinedFieldsQuery, embeddings."""

import asyncio
import dataclasses
import importlib
import subprocess
import sys
from typing import Any

import pyarrow as pa
import pytest

import arterydb

lancedb = pytest.importorskip("lancedb")
pydantic = pytest.importorskip("pydantic")


def _norm_rows(rows: list[dict[str, Any]], *, drop: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k not in drop} for row in rows]


def _make_dummy_cls(base_cls: type, calls: list[tuple[str, Any]] | None = None):
    class DeterministicDummy(base_cls):
        dim: int = 4

        def ndims(self) -> int:
            return self.dim

        def generate_embeddings(self, texts):
            if calls is not None:
                calls.append(("generate", list(texts)))
            out = []
            for text in texts:
                if text is None:
                    out.append(None)
                    continue
                low = text.lower()
                vec = [
                    float("alpha" in low) * 2.0 + float("cat" in low) * 1.0,
                    float("beta" in low) * 2.0 + float("dog" in low) * 1.0,
                    float("gamma" in low) * 2.0 + float("bird" in low) * 1.0,
                    float(len(low)) * 0.01,
                ]
                out.append(vec[: self.dim])
            return out

    return DeterministicDummy


# ---------------------------------------------------------------------------
# 1. index_stats & enriched list_indices()
# ---------------------------------------------------------------------------


def test_index_stats_and_list_indices(tmp_path):
    rows = [
        {"id": i, "text": f"document number {i}", "tags": [f"t{i % 3}"], "vector": [float(i), 1.0], "raw": b"ab"}
        for i in range(12)
    ]
    a_db = arterydb.connect(tmp_path / "artery")
    l_db = lancedb.connect(tmp_path / "lance")
    a_tbl = a_db.create_table("items", rows)
    l_tbl = l_db.create_table("items", rows)

    a_tbl.create_index("id", config=arterydb.index.BTree())
    a_tbl.create_index("tags", config=arterydb.index.LabelList())
    a_tbl.create_fts_index("text")
    a_tbl.optimize()

    l_tbl.create_index("id", config=lancedb.index.BTree())
    l_tbl.create_index("tags", config=lancedb.index.LabelList())
    l_tbl.create_index("text", config=lancedb.index.FTS())

    # Dataclass schema matches LanceDB 0.42.1's exact 5 fields.
    from arterydb.index import IndexConfig, IndexStatistics
    from lancedb.table import IndexStatistics as LanceIndexStatistics

    assert [f.name for f in dataclasses.fields(IndexStatistics)] == [
        f.name for f in dataclasses.fields(LanceIndexStatistics)
    ]
    # Positional IndexConfig(name, index_type, columns) remains backward-compatible.
    pos_cfg = IndexConfig("id_idx", "BTree", ["id"])
    assert (pos_cfg.name, pos_cfg.index_type, pos_cfg.columns) == ("id_idx", "BTree", ["id"])
    assert pos_cfg.num_indexed_rows is None

    # All four index kinds + unknown name -> None + column-name lookup.
    for name, expected_type, expected_dist in [
        ("vector_idx", "Graph", "l2"),
        ("text_idx", "FTS", None),
        ("id_idx", "BTree", None),
        ("tags_idx", "LabelList", None),
    ]:
        stats = a_tbl.index_stats(name)
        assert stats is not None
        assert isinstance(stats, IndexStatistics)
        assert stats.index_type == expected_type
        assert stats.distance_type == expected_dist
        assert stats.num_indexed_rows == 12
        assert stats.num_unindexed_rows == 0
        assert stats.num_indices >= 1
        assert stats["num_indexed_rows"] == 12
        # Column name alias works too.
        assert a_tbl.index_stats(name.removesuffix("_idx")) == stats

    for name in ("id_idx", "text_idx", "tags_idx"):
        l_stats = l_tbl.index_stats(name)
        a_stats = a_tbl.index_stats(name)
        assert l_stats is not None and a_stats is not None
        assert a_stats.num_indexed_rows == l_stats.num_indexed_rows
        assert a_stats.num_unindexed_rows == l_stats.num_unindexed_rows

    assert a_tbl.index_stats("missing_idx") is None
    assert l_tbl.index_stats("missing_idx") is None
    assert a_tbl.index_stats("raw_idx") is None

    # Enriched list_indices() carries stats matching index_stats.
    by_name = {idx.name: idx for idx in a_tbl.list_indices()}
    assert set(by_name) == {"id_idx", "text_idx", "tags_idx", "vector_idx"}
    for name, cfg in by_name.items():
        stats = a_tbl.index_stats(name)
        assert cfg.num_indexed_rows == stats.num_indexed_rows
        assert cfg.num_unindexed_rows == stats.num_unindexed_rows
        assert cfg.num_segments == stats.num_indices

    # Before & after add and optimize.
    extra = [{"id": 100 + i, "text": f"extra {i}", "tags": ["new"], "vector": [float(i), 2.0], "raw": b"cd"} for i in range(3)]
    a_tbl.add(extra)
    l_tbl.add(extra)
    for name in ("vector_idx", "text_idx", "id_idx", "tags_idx"):
        before = a_tbl.index_stats(name)
        assert before.num_indexed_rows == 12
        assert before.num_unindexed_rows == 3
    for name in ("id_idx", "text_idx", "tags_idx"):
        assert a_tbl.index_stats(name).num_unindexed_rows == l_tbl.index_stats(name).num_unindexed_rows

    a_tbl.optimize()
    l_tbl.optimize()
    for name in ("vector_idx", "text_idx", "id_idx", "tags_idx"):
        after = a_tbl.index_stats(name)
        assert after.num_indexed_rows == 15
        assert after.num_unindexed_rows == 0
    for name in ("id_idx", "text_idx", "tags_idx"):
        assert a_tbl.index_stats(name).num_indexed_rows == l_tbl.index_stats(name).num_indexed_rows
        assert a_tbl.index_stats(name).num_unindexed_rows == l_tbl.index_stats(name).num_unindexed_rows


def test_index_stats_async(tmp_path):
    async def run():
        db = await arterydb.connect_async(tmp_path / "artery_async")
        tbl = await db.create_table("items", [{"id": i, "text": f"doc {i}", "vector": [float(i), 1.0]} for i in range(5)])
        await tbl.optimize()
        stats = await tbl.index_stats("vector_idx")
        assert stats is not None
        assert stats.index_type == "Graph"
        assert stats.num_indexed_rows == 5
        assert stats.num_unindexed_rows == 0
        assert await tbl.index_stats("does_not_exist") is None

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 2. order_by
# ---------------------------------------------------------------------------


def test_order_by_parity(tmp_path):
    rows = [
        {"id": 1, "group": "b", "score": 10},
        {"id": 2, "group": "a", "score": None},
        {"id": 3, "group": "a", "score": 30},
        {"id": 4, "group": "b", "score": 20},
        {"id": 5, "group": "a", "score": 10},
        {"id": 6, "group": "b", "score": None},
    ]
    schema = pa.schema([
        pa.field("id", pa.int64()),
        pa.field("group", pa.string()),
        pa.field("score", pa.int64(), nullable=True),
    ])
    a_tbl = arterydb.connect(tmp_path / "artery").create_table("t", rows, schema=schema)
    l_tbl = lancedb.connect(tmp_path / "lance").create_table("t", rows, schema=schema)

    from arterydb.query import ColumnOrdering as AOrder
    from lancedb.query import ColumnOrdering as LOrder

    cases = [
        ("id", "id"),
        (("id", "desc"), ("id", "desc")),
        (["score", "id"], ["score", "id"]),
        ([("group", "asc"), ("score", "desc"), ("id", "asc")], [("group", "asc"), ("score", "desc"), ("id", "asc")]),
        (
            [{"column_name": "score", "ascending": True, "nulls_first": True}, ("id", "asc")],
            [{"column_name": "score", "ascending": True, "nulls_first": True}, ("id", "asc")],
        ),
        (
            [{"column_name": "score", "ascending": False, "nulls_first": False}, ("id", "asc")],
            [{"column_name": "score", "ascending": False, "nulls_first": False}, ("id", "asc")],
        ),
        (
            [AOrder(column_name="group", ascending=False), AOrder(column_name="score", ascending=True, nulls_first=True), "id"],
            [LOrder(column_name="group", ascending=False), LOrder(column_name="score", ascending=True, nulls_first=True), "id"],
        ),
    ]
    for a_ord, l_ord in cases:
        assert a_tbl.search().order_by(a_ord).to_list() == l_tbl.search().order_by(l_ord).to_list()

    # Clearing with None or [] works.
    assert len(a_tbl.search().order_by(("id", "desc")).order_by(None).to_list()) == 6
    assert len(a_tbl.search().order_by(("id", "desc")).order_by([]).to_list()) == 6

    # Combined with where + limit + offset.
    a_page = a_tbl.search().where("score IS NOT NULL").order_by([("score", "asc"), ("id", "desc")]).offset(1).limit(2).to_list()
    l_page = l_tbl.search().where("score IS NOT NULL").order_by([("score", "asc"), ("id", "desc")]).offset(1).limit(2).to_list()
    assert a_page == l_page

    # Validation errors match LanceDB 0.42.1.
    for bad, exc in [
        ("", ValueError),
        (("id", "sideways"), ValueError),
        (("id", "asc", "extra"), ValueError),
        ({"column": "id"}, ValueError),
        ({}, ValueError),
        ([123], TypeError),
    ]:
        with pytest.raises(exc):
            a_tbl.search().order_by(bad)
        with pytest.raises(exc):
            l_tbl.search().order_by(bad)

    # Async parity.
    async def run():
        a_conn = await arterydb.connect_async(tmp_path / "artery_async")
        a_atbl = await a_conn.create_table("t", rows, schema=schema)
        l_conn = await lancedb.connect_async(tmp_path / "lance_async")
        l_atbl = await l_conn.create_table("t", rows, schema=schema)
        ordering = [{"column_name": "score", "ascending": True, "nulls_first": True}, ("id", "desc")]
        a_res = await a_atbl.query().where("id >= 1").order_by(ordering).offset(1).limit(4).to_list()
        l_res = await l_atbl.query().where("id >= 1").order_by(ordering).offset(1).limit(4).to_list()
        assert a_res == l_res
        with pytest.raises(ValueError):
            a_atbl.query().order_by(("id", "bad"))

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 3. CombinedFieldsQuery
# ---------------------------------------------------------------------------


def test_combined_fields_query_parity(tmp_path):
    rows = [
        {"id": 1, "title": "rust systems", "body": "memory safety guide", "vector": [1.0, 0.0]},
        {"id": 2, "title": "python data", "body": "arrow columnar tables", "vector": [0.0, 1.0]},
        {"id": 3, "title": "rust arrow", "body": "fast columnar queries", "vector": [0.8, 0.2]},
        {"id": 4, "title": "memory tuning", "body": "rust allocator notes", "vector": [0.7, 0.3]},
        {"id": 5, "title": "rust", "body": "rust rust overview", "vector": [0.9, 0.1]},
    ]
    a_tbl = arterydb.connect(tmp_path / "artery").create_table("docs", rows)
    l_tbl = lancedb.connect(tmp_path / "lance").create_table("docs", rows)

    for tbl, fts in ((a_tbl, arterydb.index.FTS()), (l_tbl, lancedb.index.FTS())):
        tbl.create_index("title", config=fts)
        tbl.create_index("body", config=fts)

    from arterydb.query import (
        BooleanQuery as ABoolean,
        CombinedFieldsQuery as ACombined,
        FullTextOperator as AOp,
        MatchQuery as AMatch,
        Occur as AOccur,
    )
    from lancedb.query import (
        BooleanQuery as LBoolean,
        CombinedFieldsQuery as LCombined,
        FullTextOperator as LOp,
        MatchQuery as LMatch,
        Occur as LOccur,
    )

    for aq, lq in [
        (ACombined("rust memory", ["title", "body"]), LCombined("rust memory", ["title", "body"])),
        (
            ACombined("rust memory", ["title", "body"], boosts=[2.0, 1.0]),
            LCombined("rust memory", ["title", "body"], boosts=[2.0, 1.0]),
        ),
        (
            ACombined("rust memory", ["title", "body"], operator=AOp.AND),
            LCombined("rust memory", ["title", "body"], operator=LOp.AND),
        ),
        (
            ACombined("rust memory", ["title", "body"], boosts=[3.0, 1.5], operator="AND"),
            LCombined("rust memory", ["title", "body"], boosts=[3.0, 1.5], operator="AND"),
        ),
        (
            ABoolean([
                (AOccur.MUST, ACombined("rust memory", ["title", "body"])),
                (AOccur.MUST_NOT, AMatch("allocator", "body")),
            ]),
            LBoolean([
                (LOccur.MUST, LCombined("rust memory", ["title", "body"])),
                (LOccur.MUST_NOT, LMatch("allocator", "body")),
            ]),
        ),
    ]:
        a_res = a_tbl.search(aq).limit(10).to_list()
        l_res = l_tbl.search(lq).limit(10).to_list()
        assert [r["id"] for r in a_res] == [r["id"] for r in l_res]
        for ar, lr in zip(a_res, l_res):
            assert ar["_score"] == pytest.approx(lr["_score"], abs=1e-4)

    # Hybrid search with CombinedFieldsQuery text leg.
    a_hyb = (
        a_tbl.search(query_type="hybrid")
        .vector([1.0, 0.0])
        .text(ACombined("rust memory", ["title", "body"], operator=AOp.AND))
        .limit(5)
        .to_list()
    )
    l_hyb = (
        l_tbl.search(query_type="hybrid")
        .vector([1.0, 0.0])
        .text(LCombined("rust memory", ["title", "body"], operator=LOp.AND))
        .limit(5)
        .to_list()
    )
    assert [r["id"] for r in a_hyb] == [r["id"] for r in l_hyb]
    assert len(a_hyb) >= 2

    # Validation errors.
    with pytest.raises(ValueError, match="no columns"):
        ACombined("rust", [])
    with pytest.raises(ValueError, match="match the number of columns"):
        ACombined("rust", ["title", "body"], boosts=[1.0])
    with pytest.raises(ValueError, match=">= 1"):
        ACombined("rust", ["title", "body"], boosts=[0.5, 1.0])
    with pytest.raises(ValueError, match=">= 1"):
        ACombined("rust", ["title", "body"], boosts=[float("nan"), 1.0])


# ---------------------------------------------------------------------------
# 4. Embeddings & auto-embedding
# ---------------------------------------------------------------------------


def test_import_arterydb_is_lazy():
    import os
    from pathlib import Path

    env = dict(os.environ)
    py_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = f"{py_root}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else py_root
    code = (
        "import sys, arterydb; "
        "bad = [m for m in ('pydantic', 'openai', 'sentence_transformers', 'ollama', 'transformers', 'torch') if m in sys.modules]; "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True, env=env)


def test_embeddings_builtin_registry_is_lazy():
    from arterydb.embeddings import get_registry

    names = get_registry().list_functions()
    for name in ("openai", "sentence-transformers", "ollama", "huggingface"):
        assert name in names
    for pkg in ("openai", "sentence_transformers", "ollama", "transformers", "torch"):
        assert pkg not in sys.modules


def test_embeddings_registry_variables():
    from arterydb.embeddings import TextEmbeddingFunction, get_registry

    reg = get_registry()

    @reg.register("phase2_var_dummy")
    class VarDummy(TextEmbeddingFunction):
        api_key: str
        dim: int = 2

        @staticmethod
        def sensitive_keys() -> list[str]:
            return ["api_key"]

        def ndims(self) -> int:
            return self.dim

        def generate_embeddings(self, texts):
            return [[1.0] * self.dim for _ in texts]

    with pytest.raises(ValueError, match="Sensitive key"):
        reg.get("phase2_var_dummy").create(api_key="hardcoded")
    with pytest.raises(ValueError, match="Variable"):
        reg.get("phase2_var_dummy").create(api_key="$var:MISSING_KEY_PHASE2")

    reg.set_var("PHASE2_API_KEY", "secret-val")
    assert reg.get_var("PHASE2_API_KEY") == "secret-val"
    fn = reg.get("phase2_var_dummy").create(api_key="$var:PHASE2_API_KEY", dim=2)
    assert fn.api_key == "secret-val"
    assert fn.safe_model_dump() == {"api_key": "$var:PHASE2_API_KEY", "dim": 2}
    with pytest.raises(ValueError, match="colons"):
        reg.set_var("bad:name", "x")


def test_embeddings_parity_end_to_end(tmp_path):
    from arterydb.embeddings import TextEmbeddingFunction as AText, get_registry as a_get_registry
    from arterydb.pydantic import LanceModel as AModel
    from lancedb.embeddings import TextEmbeddingFunction as LText, get_registry as l_get_registry
    from lancedb.pydantic import LanceModel as LModel

    a_calls: list[tuple[str, Any]] = []
    a_reg = a_get_registry()
    l_reg = l_get_registry()
    alias = "phase2_dummy_parity"

    ADummy = a_reg.register(alias)(_make_dummy_cls(AText, a_calls))
    LDummy = l_reg.register(alias)(_make_dummy_cls(LText))

    a_func = a_reg.get(alias).create(dim=4)
    l_func = l_reg.get(alias).create(dim=4)
    assert isinstance(a_func, ADummy) and isinstance(l_func, LDummy)

    class ADoc(AModel):
        id: int
        text: str = a_func.SourceField()
        vector: list[float] = a_func.VectorField()

    class LDoc(LModel):
        id: int
        text: str = l_func.SourceField()
        vector: list[float] = l_func.VectorField()

    # VectorField defaults to None so LanceModel instances can omit it before auto-embedding.
    model_instance = ADoc(id=1, text="alpha cat")
    assert model_instance.vector is None

    # Schema metadata matches LanceDB 0.42.1 byte-for-byte.
    a_schema = ADoc.to_arrow_schema()
    l_schema = LDoc.to_arrow_schema()
    assert a_schema.metadata[b"embedding_functions"] == l_schema.metadata[b"embedding_functions"]

    a_db = arterydb.connect(tmp_path / "artery")
    l_db = lancedb.connect(tmp_path / "lance")

    # create_table with data missing vector column auto-embeds.
    seed = [
        {"id": 1, "text": "alpha cat"},
        {"id": 2, "text": "beta dog"},
        {"id": 3, "text": "gamma bird"},
    ]
    a_tbl = a_db.create_table("docs", data=seed, schema=ADoc)
    l_tbl = l_db.create_table("docs", data=seed, schema=LDoc)

    assert a_tbl.schema.metadata[b"embedding_functions"] == l_tbl.schema.metadata[b"embedding_functions"]
    assert b"artery.embedding_function" not in (a_tbl.schema.field("vector").metadata or {})
    assert list(a_tbl.embedding_functions.keys()) == list(l_tbl.embedding_functions.keys()) == ["vector"]
    assert a_tbl.embedding_functions["vector"].source_column == "text"
    assert a_tbl.embedding_functions["vector"].vector_column == "vector"

    assert sorted(a_tbl.to_arrow().to_pylist(), key=lambda r: r["id"]) == sorted(
        l_tbl.to_arrow().to_pylist(), key=lambda r: r["id"]
    )

    # add() with LanceModel instances omitting vector auto-embeds.
    a_tbl.add([ADoc(id=4, text="alpha dog")])
    l_tbl.add([{"id": 4, "text": "alpha dog"}])

    # add() with explicit vector does NOT overwrite it.
    calls_before = len(a_calls)
    a_tbl.add([{"id": 5, "text": "gamma cat", "vector": [9.0, 9.0, 9.0, 9.0]}])
    l_tbl.add([{"id": 5, "text": "gamma cat", "vector": [9.0, 9.0, 9.0, 9.0]}])
    assert len(a_calls) == calls_before

    # merge_insert() auto-embeds missing/all-None vectors.
    merge_rows = [{"id": 2, "text": "alpha beta dog"}, {"id": 6, "text": "gamma bird"}]
    a_tbl.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(merge_rows)
    l_tbl.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(merge_rows)

    assert sorted(a_tbl.to_arrow().to_pylist(), key=lambda r: r["id"]) == sorted(
        l_tbl.to_arrow().to_pylist(), key=lambda r: r["id"]
    )

    # optimize + reopen preserves embedding_functions metadata and clean field metadata.
    a_tbl.create_fts_index("text")
    l_tbl.create_index("text", config=lancedb.index.FTS())
    a_tbl.optimize()
    l_tbl.optimize()

    a_reopened = a_db.open_table("docs")
    assert a_reopened.schema.metadata[b"embedding_functions"] == l_tbl.schema.metadata[b"embedding_functions"]
    assert b"artery.embedding_function" not in (a_reopened.schema.field("vector").metadata or {})
    assert list(a_reopened.embedding_functions.keys()) == ["vector"]

    # search("text", query_type=...) for auto / vector / hybrid / fts.
    a_auto = a_reopened.search("alpha cat").limit(3).to_list()
    l_auto = l_tbl.search("alpha cat").limit(3).to_list()
    assert [r["id"] for r in a_auto] == [r["id"] for r in l_auto]
    assert "_distance" in a_auto[0] and "_distance" in l_auto[0]

    a_vec = a_reopened.search("gamma bird", query_type="vector").limit(3).to_list()
    l_vec = l_tbl.search("gamma bird", query_type="vector").limit(3).to_list()
    assert [r["id"] for r in a_vec] == [r["id"] for r in l_vec]
    assert "_distance" in a_vec[0]

    a_hyb = a_reopened.search("alpha cat", query_type="hybrid").limit(4).to_list()
    l_hyb = l_tbl.search("alpha cat", query_type="hybrid").limit(4).to_list()
    assert [r["id"] for r in a_hyb] == [r["id"] for r in l_hyb]
    for ar, lr in zip(a_hyb[:3], l_hyb[:3]):
        assert ar["_relevance_score"] == pytest.approx(lr["_relevance_score"], abs=1e-4)
    assert "_relevance_score" in a_hyb[0]

    calls_before_fts = len(a_calls)
    a_fts = a_reopened.search("gamma", query_type="fts").limit(3).to_list()
    l_fts = l_tbl.search("gamma", query_type="fts").limit(3).to_list()
    assert len(a_calls) == calls_before_fts  # FTS must NOT call embedding function.
    assert sorted(r["id"] for r in a_fts) == sorted(r["id"] for r in l_fts) == [3, 5, 6]
    assert a_fts[0]["_score"] == pytest.approx(l_fts[0]["_score"], abs=1e-4)

    # operator= on auto with embedding function raises ValueError (resolves to vector).
    with pytest.raises(ValueError, match="operator requires"):
        a_reopened.search("alpha cat", query_type="auto", operator="AND")

    # alter_columns(data_type=float16) preserves embedding metadata.
    a_reopened.alter_columns({"path": "vector", "data_type": pa.list_(pa.float16(), 4)})
    assert a_reopened.schema.metadata[b"embedding_functions"] == l_tbl.schema.metadata[b"embedding_functions"]
    assert b"artery.embedding_function" not in (a_reopened.schema.field("vector").metadata or {})

    # Async table parity: embedding_functions() coroutine & search(auto/vector/hybrid/fts).
    async def run():
        a_ac = await arterydb.connect_async(tmp_path / "artery")
        a_atbl = await a_ac.open_table("docs")
        funcs = await a_atbl.embedding_functions()
        assert list(funcs.keys()) == ["vector"]

        auto_q = await a_atbl.search("alpha cat")
        auto_res = await auto_q.limit(3).to_list()
        assert [r["id"] for r in auto_res] == [r["id"] for r in a_auto]
        assert "_distance" in auto_res[0]

        vec_q = await a_atbl.search("gamma bird", query_type="vector")
        vec_res = await vec_q.limit(3).to_list()
        assert [r["id"] for r in vec_res] == [r["id"] for r in a_vec]

        hyb_q = await a_atbl.search("alpha cat", query_type="hybrid")
        hyb_res = await hyb_q.limit(4).to_list()
        assert [r["id"] for r in hyb_res] == [r["id"] for r in a_hyb]
        assert "_relevance_score" in hyb_res[0]

        fts_before = len(a_calls)
        fts_q = await a_atbl.search("gamma", query_type="fts")
        fts_res = await fts_q.limit(3).to_list()
        assert len(a_calls) == fts_before
        assert [r["id"] for r in fts_res] == [r["id"] for r in a_fts]

    asyncio.run(run())


def test_embeddings_auto_falls_back_to_fts_without_function(tmp_path):
    tbl = arterydb.connect(tmp_path / "plain").create_table(
        "docs", [{"id": 1, "text": "hello world", "vector": [1.0, 0.0]}]
    )
    assert tbl.embedding_functions == {}
    res = tbl.search("hello").limit(5).to_list()
    assert [r["id"] for r in res] == [1]
    assert "_score" in res[0]
