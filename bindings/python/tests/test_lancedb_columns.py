"""Adding, altering and dropping columns, run against LanceDB itself and against ArteryDB."""

import datetime
import importlib

import pyarrow as pa
import pytest

SCHEMA = pa.schema(
    [
        pa.field("id", pa.int64()),
        pa.field("name", pa.string()),
        pa.field("price", pa.float64()),
        pa.field("at", pa.timestamp("us")),
        pa.field("who", pa.struct([pa.field("age", pa.int64()), pa.field("city", pa.string())])),
        pa.field("vector", pa.list_(pa.float32(), 2)),
    ]
)
START = [
    {"id": 1, "name": "x", "price": 1.5, "at": datetime.datetime(2020, 1, 1, 12), "who": {"age": 30, "city": "a"}, "vector": [1.0, 0.0]},
    {"id": 2, "name": "y", "price": 2.0, "at": None, "who": {"age": None, "city": "b"}, "vector": [0.0, 1.0]},
    {"id": 3, "name": None, "price": 3.0, "at": datetime.datetime(1969, 12, 31, 1), "who": None, "vector": [1.0, 1.0]},
    {"id": 4, "name": "w", "price": 4.0, "at": datetime.datetime(2024, 2, 29), "who": {"age": 7, "city": None}, "vector": [0.0, 0.5]},
]


@pytest.fixture(params=["lancedb", "arterydb"])
def module(request):
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return importlib.import_module(request.param)


@pytest.fixture(params=["logged", "indexed", "both"])
def table(request, module, tmp_path):
    """The same rows, after a fifth is deleted, held in each of the ways a table can hold them."""
    db = module.connect(tmp_path / "db")
    rows = [*START[:2], {**START[0], "id": 0, "price": 0.0}, *START[2:]]
    data = pa.Table.from_pylist(rows, schema=SCHEMA)
    if request.param == "both":
        table = db.create_table("t", data.slice(0, 3))
        table.optimize()
        table.add(data.slice(3))
    else:
        table = db.create_table("t", data)
        if request.param == "indexed":
            table.optimize()
    table.delete("id = 0")
    return table


def held(table):
    return sorted(table.to_arrow().to_pylist(), key=lambda row: row["id"])


def column(table, name):
    return [row[name] for row in held(table)]


@pytest.mark.parametrize(
    "expression, values, kind, nullable",
    [
        ("1", [1] * 4, pa.int64(), False),
        ("id * 2", [2, 4, 6, 8], pa.int64(), True),
        ("price / 2", [0.75, 1.0, 1.5, 2.0], pa.float64(), True),
        ("100 / id", [100, 50, 33, 25], pa.int64(), True),
        ("10 / price", [10 / 1.5, 5.0, 10 / 3.0, 2.5], pa.float64(), True),
        ("upper(name)", ["X", "Y", None, "W"], pa.string(), True),
        ("'new'", ["new"] * 4, pa.string(), False),
        ("id > 2", [False, False, True, True], pa.bool_(), True),
        ("cast(id as float)", [1.0, 2.0, 3.0, 4.0], pa.float32(), True),
        ("name", ["x", "y", None, "w"], pa.string(), True),
        ("vector", [r["vector"] for r in START], pa.list_(pa.float32(), 2), True),
        ("who", [r["who"] for r in START], SCHEMA.field("who").type, True),
        ("at", [r["at"] for r in START], pa.timestamp("us"), True),
        ("cast(NULL as bigint)", [None] * 4, pa.int64(), True),
    ],
)
def test_a_column_worked_out_from_others(table, expression, values, kind, nullable):
    table.add_columns({"made": expression})
    assert column(table, "made") == values
    field = table.schema.field("made")
    assert field.type == kind and field.nullable == nullable
    assert table.schema.names == [*SCHEMA.names, "made"]
    assert [{k: v for k, v in row.items() if k != "made"} for row in held(table)] == START


@pytest.mark.parametrize("kind", [pa.int64(), pa.string(), pa.list_(pa.float32(), 3), pa.list_(pa.int64()), pa.date32(), pa.struct([pa.field("a", pa.int64())])])
def test_a_column_to_fill_in_later(table, kind):
    table.add_columns(pa.field("later", kind))
    assert column(table, "later") == [None] * 4 and table.schema.field("later").type == kind
    assert table.count_rows("later IS NULL") == 4


def test_vectors_added_to_every_row_afterwards(table):
    table.add_columns([pa.field("emb", pa.list_(pa.float32(), 3)), pa.field("done", pa.bool_())])
    new = pa.table({"id": [1, 2, 3, 4], "emb": pa.array([[float(i), 0.0, 0.0] for i in range(4)], pa.list_(pa.float32(), 3))})
    table.merge_insert("id").when_matched_update_all().execute(new)
    assert [r["id"] for r in table.search([2.1, 0.0, 0.0], vector_column_name="emb").limit(2).to_list()] == [3, 4]
    assert column(table, "vector") == [r["vector"] for r in START]


@pytest.mark.parametrize(
    "transforms",
    [{"id": "1"}, {"made": "nope + 1"}, {"made": "id +"}, {"made": ""}, {"": "1"}, {"made": "1", "more": "made + 1"}, {"a.b": "1"},
     pa.field("made", pa.int64(), nullable=False), pa.field("id", pa.int64()), {"_rowid": "1"}, {"made": "1 / (id - 1)"}],
)  # fmt: skip
def test_columns_that_cannot_be_added(table, transforms):
    with pytest.raises((ValueError, RuntimeError)):
        table.add_columns(transforms)
    assert table.schema == SCHEMA and held(table) == START


@pytest.mark.parametrize(
    "names, left",
    [
        (["name"], ["id", "price", "at", "who", "vector"]),
        (["vector", "price"], ["id", "name", "at", "who"]),
        (["who"], ["id", "name", "price", "at", "vector"]),
        (["who.age", "who.city"], ["id", "name", "price", "at", "vector"]),
        (["price", "price"], ["id", "name", "at", "who", "vector"]),
        ([], SCHEMA.names),
    ],
)
def test_dropping_columns(table, names, left):
    table.drop_columns(names)
    assert table.schema.names == left
    assert held(table) == [{k: row[k] for k in left} for row in START]


def test_dropping_a_part_of_a_struct(table):
    table.drop_columns(["who.age"])
    assert table.schema.field("who").type == pa.struct([pa.field("city", pa.string())])
    assert column(table, "who") == [{"city": "a"}, {"city": "b"}, None, {"city": None}]


@pytest.mark.parametrize("names", [["nope"], ["who.nope"], SCHEMA.names, ["name", "nope"]])
def test_columns_that_cannot_be_dropped(table, names):
    with pytest.raises(ValueError):
        table.drop_columns(names)
    assert table.schema == SCHEMA and held(table) == START


def test_renaming(table):
    table.alter_columns({"path": "name", "rename": "title"}, {"path": "who.city", "rename": "town"}, {"path": "vector", "rename": "v"})
    assert table.schema.names == ["id", "title", "price", "at", "who", "v"]
    assert column(table, "title") == ["x", "y", None, "w"]
    assert column(table, "who")[:2] == [{"age": 30, "town": "a"}, {"age": None, "town": "b"}]
    assert table.search([1.0, 0.1]).limit(1).to_list()[0]["id"] == 1
    assert table.count_rows("title = 'x'") == 1
    table.alter_columns({"path": "id", "rename": "price"}, {"path": "price", "rename": "id"})
    assert sorted(table.to_arrow()["price"].to_pylist()) == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "path, kind, values",
    [
        ("id", pa.int32(), [1, 2, 3, 4]),
        ("id", pa.uint8(), [1, 2, 3, 4]),
        ("id", pa.int64(), [1, 2, 3, 4]),
        ("price", pa.float32(), [1.5, 2.0, 3.0, 4.0]),
        ("price", pa.float16(), [1.5, 2.0, 3.0, 4.0]),
        ("at", pa.timestamp("s"), [r["at"] for r in START]),
    ],
)
def test_types_of_the_same_kind(table, path, kind, values):
    table.alter_columns({"path": path, "data_type": kind})
    assert table.schema.field(path).type == kind
    assert column(table, path) == values
    table.optimize()
    assert column(table, path) == values


US = pa.timestamp("us")


@pytest.mark.parametrize(
    "old, value, new",
    [
        (US, 1_500_000, pa.timestamp("ms")),
        (US, 1_500_000, pa.timestamp("s")),
        (US, -1_500_000, pa.timestamp("s")),
        (US, -2_000_000, pa.timestamp("s")),
        (US, 1_500_000, pa.timestamp("us", "UTC")),
        (US, 5 * 86_400_000_000, pa.date32()),
        (US, -5 * 86_400_000_000, pa.date32()),
        (US, 5 * 86_400_000_000 + 1, pa.date32()),
        (pa.timestamp("s"), 10**12, pa.timestamp("ns")),
        (pa.timestamp("s", "Europe/Paris"), 10**9, pa.timestamp("ms", "Asia/Tokyo")),
        (pa.date32(), 5, US),
        (pa.duration("us"), 2_000_000, pa.duration("s")),
        (pa.duration("us"), 1_500_000, pa.duration("s")),
        (pa.time64("us"), 2_000_000, pa.time32("s")),
        (pa.time64("us"), 1_500_000, pa.time32("s")),
        (pa.duration("us"), 2_000_000, US),
    ],
)
@pytest.mark.parametrize("indexed", [False, True])
def test_times_are_never_cut_short(tmp_path, old, value, new, indexed):
    def outcome(name):
        width = pa.int32() if old in (pa.date32(), pa.time32("s")) else pa.int64()
        rows = pa.table({"id": [1, 2], "at": pa.array([value, None], width).cast(old)})
        table = importlib.import_module(name).connect(tmp_path / name).create_table("t", rows)
        if indexed:
            table.optimize()
        try:
            table.alter_columns({"path": "at", "data_type": new})
        except (ValueError, RuntimeError):
            return "refused"
        return table.schema.field("at").type, table.to_arrow()["at"].to_pylist()

    pytest.importorskip("lancedb")
    assert outcome("arterydb") == outcome("lancedb")


def test_vectors_in_half_the_space(table):
    table.alter_columns({"path": "vector", "data_type": pa.list_(pa.float16(), 2)})
    assert [v and [float(x) for x in v] for v in column(table, "vector")] == [r["vector"] for r in START]


@pytest.mark.parametrize(
    "alterations",
    [
        [{"path": "nope", "rename": "a"}],
        [{"path": "id", "rename": "name"}],
        [{"path": "id", "rename": ""}],
        [{"path": "id", "rename": "a.b"}],
        [{"path": "name", "nullable": False}],
        [{"path": "id", "data_type": pa.string()}],
        [{"path": "id", "data_type": pa.float64()}],
        [{"path": "price", "data_type": pa.int64()}],
        [{"path": "name", "data_type": pa.int64()}],
        [{"path": "vector", "data_type": pa.list_(pa.float32(), 3)}],
        [{"path": "price", "rename": "cost"}, {"path": "nope", "rename": "a"}],
        [{"path": "id"}],
        [{"path": "id", "renamed": "a"}],
    ],
)
def test_alterations_that_cannot_be(table, alterations):
    with pytest.raises((ValueError, RuntimeError)):
        table.alter_columns(*alterations)
    assert table.schema == SCHEMA and held(table) == START


def test_a_number_that_does_not_fit_the_new_type(table):
    table.update(where="id = 2", values_sql={"price": "1e300", "id": "3000000000"})
    before = held(table)
    for path, kind in [("id", pa.int32()), ("price", pa.float32())]:
        with pytest.raises((ValueError, RuntimeError)):
            table.alter_columns({"path": path, "data_type": kind})
    assert held(table) == before and table.schema == SCHEMA


def test_whether_nulls_are_allowed(table):
    table.alter_columns({"path": "id", "nullable": False})
    assert not table.schema.field("id").nullable
    with pytest.raises((ValueError, RuntimeError)):
        table.add([{**START[0], "id": None}])
    table.alter_columns({"path": "id", "nullable": True})
    table.add([{**START[0], "id": None}])
    assert table.count_rows("id IS NULL") == 1


def test_new_rows_have_the_new_columns(table):
    table.add_columns({"twice": "id * 2"})
    table.drop_columns(["name"])
    table.add([{**{k: v for k, v in START[0].items() if k != "name"}, "id": 9, "twice": 7}])
    table.optimize()
    assert column(table, "twice") == [2, 4, 6, 8, 7]
    assert table.search([1.0, 0.0]).where("twice = 7").limit(5).to_list()[0]["id"] == 9


def test_another_open_table_sees_the_change(table, module, tmp_path):
    other = module.connect(tmp_path / "db").open_table("t")
    table.add_columns({"twice": "id * 2"})
    if module.__name__ == "lancedb":
        other.checkout_latest()
    assert column(other, "twice") == [2, 4, 6, 8]
