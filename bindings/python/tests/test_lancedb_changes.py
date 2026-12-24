"""Changing rows, run against LanceDB itself and against ArteryDB."""

import datetime
import importlib
import math

import pyarrow as pa
import pytest

SCHEMA = pa.schema(
    [
        pa.field("id", pa.int64()),
        pa.field("name", pa.string()),
        pa.field("price", pa.float64()),
        pa.field("vector", pa.list_(pa.float32(), 2)),
    ]
)


def rows(*items):
    names = SCHEMA.names
    return pa.Table.from_pylist([dict(zip(names, item)) for item in items], schema=SCHEMA)


START = [
    (1, "x", 1.0, [1.0, 0.0]),
    (2, "y", 2.0, [0.0, 1.0]),
    (3, None, 3.0, [1.0, 1.0]),
    (4, "w", 4.0, [2.0, 2.0]),
]


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture(params=["logged", "indexed", "both"])
def table(request, module, tmp_path):
    """The same rows, held in each of the ways a table can hold them."""
    db = module.connect(tmp_path / "db")
    if request.param == "both":
        table = db.create_table("t", rows(*START[:2]))
        table.optimize()
        table.add(rows(*START[2:]))
        return table
    table = db.create_table("t", rows(*START))
    if request.param == "indexed":
        table.optimize()
    return table


def held(table):
    return sorted((r["id"], r["name"], r["price"], r["vector"]) for r in table.to_arrow().to_pylist())


def changed(**by_id):
    """`START` with some rows replaced, by `r<id>`."""
    return [by_id.get(f"r{row[0]}", row) for row in START]


def upsert(table, on="id"):
    return table.merge_insert(on).when_matched_update_all().when_not_matched_insert_all()


def counts(result):
    return result.num_inserted_rows, result.num_updated_rows, result.num_deleted_rows


def test_update_some_rows(table):
    assert table.update(where="id = 2", values={"price": 9}).rows_updated == 1
    assert held(table) == changed(r2=(2, "y", 9.0, [0.0, 1.0]))
    assert table.search([0.0, 1.0]).limit(1).to_list()[0]["price"] == 9.0
    assert table.count_rows("price = 2") == 0


def test_update_every_row(table):
    assert table.update(values={"name": "same"}).rows_updated == 4
    assert [r[1] for r in held(table)] == ["same"] * 4


def test_update_no_rows(table):
    assert table.update(where="id = 99", values={"price": 9}).rows_updated == 0
    assert held(table) == START


def test_update_several_columns_and_a_vector(table):
    table.update("id = 1", {"name": None, "vector": [5, 5]})
    assert held(table) == changed(r1=(1, None, 1.0, [5.0, 5.0]))
    [row] = table.search([5.0, 5.0]).limit(1).to_list()
    assert (row["id"], row["_distance"]) == (1, 0.0)


def test_update_with_a_numpy_vector(table):
    numpy = pytest.importorskip("numpy")
    table.update("id = 1", {"vector": numpy.array([6, 5], dtype="float32")})
    assert held(table)[0][3] == [6.0, 5.0]


def test_rows_can_be_updated_again_and_after_optimize(table):
    for price in range(5):
        table.update("id = 2", {"price": price})
    table.optimize()
    table.update("id = 2", {"price": 7})
    assert held(table) == changed(r2=(2, "y", 7.0, [0.0, 1.0]))


@pytest.mark.parametrize(
    "column, value, stored",
    [
        ("price", "7.5", 7.5),
        ("price", True, 1.0),
        ("price", math.inf, math.inf),
        ("id", 7.6, 7),
        ("id", -7.6, -7),
        ("name", 5, "5"),
        ("name", 1.5, "1.5"),
        ("name", True, "true"),
        ("name", datetime.date(2020, 1, 2), "2020-01-02"),
        ("name", "o'neil \\ \n\"", "o'neil \\ \n\""),
    ],
)
def test_update_converts_values_to_the_column(table, column, value, stored):
    table.update(where="price = 1", values={column: value})
    assert [r[column] for r in table.to_arrow().to_pylist() if r["vector"] == [1.0, 0.0]] == [stored]


@pytest.mark.parametrize(
    "arguments",
    [
        {"values": {"price": "abc"}},
        {"values": {"vector": [1, 2, 3]}},
        {"values": {"nope": 1}},
        {"values": {"id": 2**63}},
        {"values": {}},
        {"where": "id = 1"},
        {"where": "nope = 1", "values": {"price": 1}},
        {"where": "id = 1", "values": {"price": 1}, "values_sql": {"name": "'a'"}},
    ],
)
def test_bad_updates_change_nothing(table, arguments):
    with pytest.raises(ValueError):
        table.update(**arguments)
    assert held(table) == START


@pytest.mark.parametrize(
    "where, expressions, stored",
    [
        ("id = 2", {"price": "price * 10 + id"}, (2, "y", 22.0, [0.0, 1.0])),
        ("id = 2", {"price": "id", "id": "price + 40"}, (42, "y", 2.0, [0.0, 1.0])),
        ("id = 2", {"name": "upper(name)"}, (2, "Y", 2.0, [0.0, 1.0])),
        ("id = 2", {"name": '"id"'}, (2, "id", 2.0, [0.0, 1.0])),
        ("id = 2", {"name": "id"}, (2, "2", 2.0, [0.0, 1.0])),
        ("id = 2", {"id": "2.7"}, (2, "y", 2.0, [0.0, 1.0])),
        ("id = 2", {"price": "'1.5'"}, (2, "y", 1.5, [0.0, 1.0])),
        ("id = 2", {"name": "NULL"}, (2, None, 2.0, [0.0, 1.0])),
        ("id = 2", {"vector": "vector", "price": "price"}, (2, "y", 2.0, [0.0, 1.0])),
        ("id = 2", {"vector": "NULL"}, (2, "y", 2.0, None)),
        ("id = 2", {"price": "1 / (id - 1)"}, (2, "y", 1.0, [0.0, 1.0])),
        ("id = 77", {"id": "1 / (id - id)"}, (2, "y", 2.0, [0.0, 1.0])),
    ],
)
def test_update_with_expressions(table, where, expressions, stored):
    result = table.update(where=where, values_sql=expressions)
    assert result.rows_updated == (where == "id = 2")
    assert held(table) == sorted(changed(r2=stored), key=lambda r: r[0])


@pytest.mark.parametrize(
    "expressions",
    [{"id": "1 / 0"}, {"id": "'x'"}, {"nope": "1"}, {"ID": "1"}, {"id": "id +"}, {"id": ""}, {"id": "nope"}, {"vector": "id"}, {}],
)
def test_bad_expressions_change_nothing(table, expressions):
    with pytest.raises((ValueError, RuntimeError)):
        table.update(values_sql=expressions)
    assert held(table) == START


@pytest.mark.parametrize(
    "where, updated",
    [
        ("target.price < source.price", [1, 3]),
        ("source.price > 100", []),
        ("target.name = 'y' or source.price = 9", [1, 2, 3]),
        ("target.name is null", [3]),
        ("name = 'x'", [1]),
        ("target.price * 2 < source.price and not source.id = 3", [1]),
    ],
)
def test_update_matches_with_a_condition(table, where, updated):
    prices = {1: 9.0, 2: 0.5, 3: 9.0, 5: 9.0}
    new = pa.table({"id": list(prices), "price": list(prices.values())})
    builder = table.merge_insert("id").when_matched_update_all(where=where).when_not_matched_insert_all()
    assert counts(builder.execute(new)) == (1, len(updated), 0)
    want = [(*r[:2], prices[r[0]] if r[0] in updated else r[2], r[3]) for r in START]
    assert held(table) == [*want, (5, None, 9.0, None)]


def test_a_condition_can_settle_which_of_two_rows_matches(table):
    new = pa.table({"id": [1, 1], "price": [0.0, 7.0]})
    assert counts(table.merge_insert("id").when_matched_update_all(where="source.price > 0").execute(new)) == (0, 1, 0)
    assert held(table) == changed(r1=(1, "x", 7.0, [1.0, 0.0]))
    with pytest.raises(ValueError):
        table.merge_insert("id").when_matched_update_all(where="source.price >= 0").execute(new)


@pytest.mark.parametrize("where", ["price = 1", "target.nope = 1", "source.name = 'x'", "target.price <"])
def test_bad_conditions_change_nothing(table, where):
    new = pa.table({"id": [1], "price": [7.0]})
    with pytest.raises(ValueError):
        table.merge_insert("id").when_matched_update_all(where=where).execute(new)
    assert held(table) == START


def test_upsert(table):
    result = upsert(table).execute(rows((3, "n", 0.0, [9.0, 9.0]), (5, "m", 0.5, [8.0, 8.0])))
    assert counts(result) == (1, 1, 0)
    assert held(table) == [*changed(r3=(3, "n", 0.0, [9.0, 9.0])), (5, "m", 0.5, [8.0, 8.0])]
    assert table.search([9.0, 9.0]).limit(1).to_list()[0]["id"] == 3


def test_insert_only_new_rows(table):
    new = rows((3, "n", 0.0, [9.0, 9.0]), (5, "m", 0.5, [8.0, 8.0]))
    assert counts(table.merge_insert("id").when_not_matched_insert_all().execute(new)) == (1, 0, 0)
    assert held(table) == [*START, (5, "m", 0.5, [8.0, 8.0])]


def test_update_only_known_rows(table):
    new = rows((3, "n", 0.0, [9.0, 9.0]), (5, "m", 0.5, [8.0, 8.0]))
    assert counts(table.merge_insert("id").when_matched_update_all().execute(new)) == (0, 1, 0)
    assert held(table) == changed(r3=(3, "n", 0.0, [9.0, 9.0]))


def test_replace_everything_else(table):
    new = rows((3, "n", 0.0, [9.0, 9.0]), (5, "m", 0.5, [8.0, 8.0]))
    assert counts(upsert(table).when_not_matched_by_source_delete().execute(new)) == (1, 1, 3)
    assert [r[0] for r in held(table)] == [3, 5]


def test_delete_some_of_what_is_not_in_the_source(table):
    new = rows((3, "n", 0.0, [9.0, 9.0]))
    assert counts(upsert(table).when_not_matched_by_source_delete("id < 2").execute(new)) == (0, 1, 1)
    assert [r[0] for r in held(table)] == [2, 3, 4]


def test_only_delete(table):
    merge = table.merge_insert("id").when_not_matched_by_source_delete()
    assert counts(merge.execute(rows((3, "n", 0.0, [9.0, 9.0])))) == (0, 0, 3)
    assert held(table) == [START[2]]


def test_an_empty_source(table):
    assert counts(upsert(table).execute(rows())) == (0, 0, 0)
    assert held(table) == START
    assert counts(upsert(table).when_not_matched_by_source_delete().execute(rows())) == (0, 0, 4)
    assert table.count_rows() == 0


def test_two_source_rows_for_one_row_are_refused(table):
    with pytest.raises(ValueError, match="(?i)ambiguous"):
        upsert(table).execute(rows((3, "a", 0.0, [9.0, 9.0]), (3, "b", 0.0, [9.0, 9.0])))
    assert held(table) == START


def test_repeated_new_rows_are_all_inserted(table):
    new = rows((7, "a", 0.0, [9.0, 9.0]), (7, "b", 0.0, [9.0, 9.0]))
    assert counts(upsert(table).execute(new)) == (2, 0, 0)
    assert [r[:2] for r in held(table)][4:] == [(7, "a"), (7, "b")]


def test_one_source_row_updates_every_row_with_its_key(table):
    table.add(rows((3, "again", 3.5, [1.0, 1.0])))
    assert counts(upsert(table).execute(rows((3, "n", 0.0, [9.0, 9.0])))) == (0, 2, 0)
    assert held(table)[2:4] == [(3, "n", 0.0, [9.0, 9.0])] * 2


def test_two_keys(table):
    new = rows((1, "x", 0.0, [9.0, 9.0]), (2, "x", 0.0, [9.0, 9.0]))
    assert counts(upsert(table, ["id", "name"]).execute(new)) == (1, 1, 0)
    assert [r[:3] for r in held(table)] == [(1, "x", 0.0), (2, "x", 0.0), (2, "y", 2.0), (3, None, 3.0), (4, "w", 4.0)]


def test_nulls_match_nothing(table):
    new = rows((70, None, 0.0, [9.0, 9.0]), (71, "x", 0.0, [9.0, 9.0]))
    assert counts(upsert(table, "name").execute(new)) == (1, 1, 0)
    assert [r[0] for r in held(table)] == [2, 3, 4, 70, 71]


def test_a_number_with_a_fraction_as_key(table):
    table.update("id = 1", {"price": math.nan})
    table.update("id = 2", {"price": 0.0})
    new = rows((8, "nan", math.nan, [9.0, 9.0]), (9, "zero", -0.0, [9.0, 9.0]))
    assert counts(upsert(table, "price").execute(new)) == (0, 2, 0)
    assert [r[0] for r in held(table)] == [3, 4, 8, 9]


def test_columns_the_source_lacks_stay_or_start_as_null(table):
    new = pa.table({"id": [4, 8], "price": [77.0, 78.0]})
    assert counts(upsert(table).execute(new)) == (1, 1, 0)
    assert held(table) == [*START[:3], (4, "w", 77.0, [2.0, 2.0]), (8, None, 78.0, None)]


def test_columns_in_any_order_and_dictionaries(table):
    upsert(table).execute(rows((3, "n", 0.0, [9.0, 9.0])).select(["vector", "price", "name", "id"]))
    upsert(table).execute([{"id": 4, "name": "d", "price": 1.0, "vector": [1.0, 1.0]}])
    assert held(table)[2:] == [(3, "n", 0.0, [9.0, 9.0]), (4, "d", 1.0, [1.0, 1.0])]


def test_bad_merges_change_nothing(table):
    new = rows((3, "n", 0.0, [9.0, 9.0]))
    for merge, source in [
        (table.merge_insert("id"), new),
        (upsert(table, "nope"), new),
        (upsert(table, []), new),
        (upsert(table), new.drop_columns(["id"])),
        (upsert(table), new.append_column("extra", pa.array([1]))),
    ]:
        with pytest.raises(ValueError):
            merge.execute(source)
    assert held(table) == START


def test_a_long_list_of_keys(table):
    """More keys than an index lookup is worth, over rows in and out of segments."""
    many = [(i, f"n{i}", float(i), [float(i), 1.0]) for i in range(3000)]
    upsert(table).execute(rows(*many[:2000]))
    table.optimize()
    assert counts(upsert(table).execute(rows(*many[1000:]))) == (1000, 1000, 0)
    assert held(table) == many
