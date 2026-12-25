"""Wave 3A LanceDB 0.42.1 parity tests: UInt64, Map, Decimal/Binary filters, alter_columns, lazy update."""

import decimal

import pyarrow as pa
import pytest

import arterydb
from arterydb import migrate

lancedb = pytest.importorskip("lancedb")


def _ids(table, where=None):
    q = table.search()
    if where is not None:
        q = q.where(where)
    return sorted(q.select(["id"]).to_arrow()["id"].to_pylist())


def _both(tmp_path, name, data):
    a_tbl = arterydb.connect(tmp_path / "artery").create_table(name, data=data)
    l_tbl = lancedb.connect(tmp_path / "lance").create_table(name, data=data)
    return a_tbl, l_tbl


def test_uint64_parity_and_roundtrip(tmp_path):
    rows = pa.table(
        {
            "id": [1, 2, 3, 4, 5],
            "u": pa.array([0, 2**63 - 1, 2**63, 2**64 - 1, None], pa.uint64()),
        }
    )
    a_tbl, l_tbl = _both(tmp_path, "u", rows)

    assert a_tbl.schema.field("u").type == pa.uint64()
    assert a_tbl.to_arrow().to_pylist() == l_tbl.to_arrow().to_pylist()
    assert a_tbl.index_stats("u_idx") is None
    assert l_tbl.index_stats("u_idx") is None
    assert "u_idx" not in [idx.name for idx in a_tbl.list_indices()]

    predicates = [
        "u = 0",
        "u = 9223372036854775808",
        "u = 18446744073709551615",
        "u = CAST(18446744073709551615 AS BIGINT UNSIGNED)",
        "u < 9223372036854775808",
        "u <= 9223372036854775807",
        "u > 9223372036854775807",
        "u >= 9223372036854775808",
        "u IN (0, 18446744073709551615)",
        "u BETWEEN 9223372036854775807 AND 9223372036854775808",
        "u IS DISTINCT FROM 9223372036854775808",
        "u IS NOT DISTINCT FROM 9223372036854775808",
        "u IS NOT DISTINCT FROM NULL",
    ]
    for stage in ("logged", "optimized"):
        for pred in predicates:
            assert _ids(a_tbl, pred) == _ids(l_tbl, pred), (stage, pred)
        assert (
            a_tbl.search().order_by("u").select(["id"]).to_arrow()["id"].to_pylist()
            == l_tbl.search().order_by("u").select(["id"]).to_arrow()["id"].to_pylist()
        ), stage
        assert a_tbl.to_arrow().to_pylist() == l_tbl.to_arrow().to_pylist(), stage
        a_tbl.optimize()
        l_tbl.optimize()


def test_map_parity_element_at_and_migrate(tmp_path):
    map_type = pa.map_(pa.string(), pa.int64(), keys_sorted=False)
    rows = pa.table(
        {
            "id": [1, 2, 3, 4],
            "m": pa.array(
                [[("a", 10), ("b", 20)], [("a", 30)], [], None],
                map_type,
            ),
            "xs": pa.array([[100, 200, 300], [400, None], [], None], pa.list_(pa.int32())),
        }
    )
    a_tbl, l_tbl = _both(tmp_path, "m", rows)

    assert a_tbl.schema.field("m").type == map_type
    assert a_tbl.index_stats("m_idx") is None
    assert l_tbl.index_stats("m_idx") is None
    assert "m_idx" not in [idx.name for idx in a_tbl.list_indices()]

    for stage in ("logged", "optimized"):
        assert a_tbl.to_arrow().to_pylist() == l_tbl.to_arrow().to_pylist(), stage
        for expr in ("element_at(m, 'a')[1]", "element_at(m, 'z')[1]", "array_element(xs, 2)"):
            a_res = a_tbl.search().select({"id": "id", "v": expr}).to_arrow().to_pylist()
            l_res = l_tbl.search().select({"id": "id", "v": expr}).to_arrow().to_pylist()
            assert sorted(a_res, key=lambda r: r["id"]) == sorted(l_res, key=lambda r: r["id"]), (stage, expr)
        for pred in ("element_at(m, 'a')[1] = 10", "element_at(m, 'b')[1] = 20"):
            assert _ids(a_tbl, pred) == _ids(l_tbl, pred), (stage, pred)
        a_tbl.optimize()
        l_tbl.optimize()

    # ArteryDB preserves keys_sorted=True even though LanceDB 0.42.1 rejects it.
    sorted_type = pa.map_(pa.string(), pa.int64(), keys_sorted=True)
    sorted_rows = pa.table({"id": [1], "m": pa.array([[("a", 1), ("b", 2)]], sorted_type)})
    s_tbl = arterydb.connect(tmp_path / "sorted").create_table("ms", sorted_rows)
    assert s_tbl.schema.field("m").type == sorted_type
    assert s_tbl.schema.field("m").type.keys_sorted is True
    s_tbl.optimize()
    assert s_tbl.to_arrow().to_pylist() == sorted_rows.to_pylist()

    # Migrate a LanceDB table with a map column natively without --skip-unsupported.
    assert migrate.main([str(tmp_path / "lance"), "--to", str(tmp_path / "migrated")]) == 0
    migrated = arterydb.connect(tmp_path / "migrated").open_table("m")
    assert migrated.schema.field("m").type == map_type
    assert migrated.to_arrow().to_pylist() == rows.to_pylist()


def test_decimal128_comparisons_and_cast(tmp_path):
    rows = pa.table(
        {
            "id": [1, 2, 3, 4],
            "d": pa.array(
                [decimal.Decimal("-1.50"), decimal.Decimal("1.50"), decimal.Decimal("2.00"), None],
                pa.decimal128(10, 2),
            ),
        }
    )
    a_tbl, l_tbl = _both(tmp_path, "d", rows)
    predicates = [
        "d = CAST('1.50' AS DECIMAL(10, 2))",
        "d != CAST('1.50' AS DECIMAL(10, 2))",
        "d < CAST('1.50' AS DECIMAL(10, 2))",
        "d <= CAST('1.50' AS DECIMAL(10, 2))",
        "d > CAST('1.50' AS DECIMAL(10, 2))",
        "d >= CAST('1.50' AS DECIMAL(10, 2))",
        "d < 0",
        "d BETWEEN CAST('-1.50' AS DECIMAL(10, 2)) AND CAST('1.50' AS DECIMAL(10, 2))",
        "d IS DISTINCT FROM CAST('1.50' AS DECIMAL(10, 2))",
        "d IS NOT DISTINCT FROM CAST('1.50' AS DECIMAL(10, 2))",
        "d IS NOT DISTINCT FROM NULL",
        "d IS DISTINCT FROM NULL",
    ]
    for stage in ("logged", "optimized"):
        for pred in predicates:
            assert _ids(a_tbl, pred) == _ids(l_tbl, pred), (stage, pred)
        a_tbl.optimize()
        l_tbl.optimize()


def test_binary_and_fixed_size_binary_comparisons_and_hex_literals(tmp_path):
    rows = pa.table(
        {
            "id": [1, 2, 3, 4],
            "b": pa.array([b"\x00\x01", b"\x0a\x0b", b"\xff", None], pa.binary()),
            "fb": pa.array([b"ab", b"cd", b"ef", None], pa.binary(2)),
        }
    )
    a_tbl, l_tbl = _both(tmp_path, "b", rows)
    predicates = [
        "b = X'0a0b'",
        "b = x'0A0B'",
        "b > x'01'",
        "b <= X'0a0b'",
        "b = CAST('ab' AS BINARY)",
        "b = CAST(X'ff' AS BINARY)",
        "fb = X'6364'",
        "fb < X'6566'",
        "b IS NOT DISTINCT FROM X'ff'",
        "b IS DISTINCT FROM X'ff'",
        "b IS NOT DISTINCT FROM NULL",
        "fb IS DISTINCT FROM X'6162'",
        "fb IS NOT DISTINCT FROM X'6162'",
    ]
    for stage in ("logged", "optimized"):
        for pred in predicates:
            assert _ids(a_tbl, pred) == _ids(l_tbl, pred), (stage, pred)
        assert _ids(a_tbl, "b = CAST(X'ff' AS VARBINARY)") == [3], stage
        a_tbl.optimize()
        l_tbl.optimize()


def test_alter_columns_decimal_rescale_and_list_widening(tmp_path):
    dec_rows = pa.table(
        {
            "id": [1, 2],
            "d": pa.array([decimal.Decimal("12.30"), None], pa.decimal128(10, 2)),
        }
    )
    a_dec, l_dec = _both(tmp_path, "dec", dec_rows)
    for target in (pa.decimal128(12, 3), pa.decimal128(10, 1)):
        a_dec.alter_columns({"path": "d", "data_type": target})
        l_dec.alter_columns({"path": "d", "data_type": target})
        assert a_dec.schema.field("d").type == l_dec.schema.field("d").type == target
        assert a_dec.to_arrow()["d"].to_pylist() == l_dec.to_arrow()["d"].to_pylist()

    before_a = a_dec.to_arrow().to_pylist()
    before_l = l_dec.to_arrow().to_pylist()
    for tbl in (a_dec, l_dec):
        with pytest.raises((ValueError, RuntimeError)):
            tbl.alter_columns({"path": "d", "data_type": pa.decimal128(10, 0)})
    assert a_dec.schema.field("d").type == pa.decimal128(10, 1)
    assert l_dec.schema.field("d").type == pa.decimal128(10, 1)
    assert a_dec.to_arrow().to_pylist() == before_a
    assert l_dec.to_arrow().to_pylist() == before_l

    list_rows = pa.table(
        {
            "id": [1, 2],
            "li": pa.array([[1, 2], None], pa.list_(pa.int32())),
            "lf": pa.array([[1.5, 2.5], None], pa.list_(pa.float32())),
        }
    )
    a_lst, l_lst = _both(tmp_path, "lst", list_rows)
    for path, target in (("li", pa.list_(pa.int64())), ("lf", pa.list_(pa.float64()))):
        a_lst.alter_columns({"path": path, "data_type": target})
        l_lst.alter_columns({"path": path, "data_type": target})
        assert a_lst.schema.field(path).type == l_lst.schema.field(path).type == target
        assert a_lst.to_arrow()[path].to_pylist() == l_lst.to_arrow()[path].to_pylist()

    # Cross-kind list numeric change is refused atomically.
    for tbl in (a_lst, l_lst):
        with pytest.raises((ValueError, RuntimeError)):
            tbl.alter_columns({"path": "li", "data_type": pa.list_(pa.float64())})
    assert a_lst.schema.field("li").type == pa.list_(pa.int64())
    assert l_lst.schema.field("li").type == pa.list_(pa.int64())


def test_update_values_sql_lazy_div_zero_when_no_rows_match(tmp_path):
    rows = pa.table({"id": [1, 2], "n": [10, 20]})
    a_tbl, l_tbl = _both(tmp_path, "n", rows)

    a_res = a_tbl.update(where="id = 999", values_sql={"n": "1 / 0"})
    l_res = l_tbl.update(where="id = 999", values_sql={"n": "1 / 0"})
    assert a_res.rows_updated == l_res.rows_updated == 0
    assert a_tbl.to_arrow().to_pylist() == l_tbl.to_arrow().to_pylist()

    for tbl in (a_tbl, l_tbl):
        with pytest.raises((ValueError, RuntimeError)):
            tbl.update(where="id = 1", values_sql={"n": "1 / 0"})
    assert a_tbl.to_arrow().to_pylist() == l_tbl.to_arrow().to_pylist()
