"""SQL expressions in `where` and `select` give what the installed LanceDB gives, value by value."""

import math

import pyarrow as pa
import pytest

import arterydb

lancedb = pytest.importorskip("lancedb")

ROWS = pa.table({
    "id": pa.array(range(6), pa.int64()),
    "a": pa.array([1, -7, None, 2**63 - 1, 0, 10], pa.int64()),
    "b": pa.array([2, 2, 3, 1, 4, None], pa.int64()),
    "x": pa.array([1.5, -0.0, math.nan, None, math.inf, 2.5], pa.float64()),
    "f": pa.array([1.1, 2.5, None, 0.1, 3.0, -3.7], pa.float32()),
    "s": pa.array(["Hello", "été Ünï", "", None, "12", "a.b%c_"]),
    "u": pa.array(["hello", "x", "", "q", "12.5", " pad  "]),
    "p": pa.array([True, False, None, True, False, True]),
    "my col": pa.array([1, 2, 3, 4, 5, 6], pa.int64()),
    "v": pa.array([[0.0, 1.0]] * 6, pa.list_(pa.float32(), 2)),
})

CONDITIONS = """
a = b
a < b
a != `my col`
"my col" > 3
"my col" = id + 1
s = u
lower(s) = u
a > x
x = x
x >= a
a + b > 5
a % 2 = 0
-a > 0
a - 1 < a
a * 2 = 2 or b / 2 = 1
a << 2 = 4
a / b * b + a % b = a
x * 2 >= 3 and x is not null
a in (b, 1, null)
a not in (b, 1)
a not in (1, null)
a = null
a between b and 100
a not between -10 and b
a is distinct from b
a is not distinct from b
a is distinct from null
s is not distinct from null
(s is distinct from u) = true
p is not false
(a > 0) = p
s ilike 'h%'
s ilike 'ÉTÉ%'
s not ilike '%B%'
s like '%\\%%'
s like u
s ~ '^[a-z]'
s ~* '^h'
s !~ 'l+'
s !~* 'HELLO'
regexp_match(s, 'l+')
not regexp_match(s, 'l+')
regexp_like(s, 'H', 'i') and a > 0
length(s) > 4
coalesce(a, b) > 2
nullif(a, 1) is null
cast(u as string) = '12.5'
cast(a as string) like '%0'
starts_with(s, 'He') or contains(u, 'a')
s || u = 'Hellohello'
"s" = 'Hello'
not (a > 0 or x > 2)
abs(x) = 0 -- a comment
f = 1.1
f in (1.1, 0.1)
f + 1 > 2.1
f <= x
f is distinct from 2.5
""".strip().splitlines()

VALUES = """
id
my col
a + b
a - b * 2
(a - b) * 2
a * 3
a / 3
a % 3
a << b
a >> 1
-x
x / 0.0
x % 0.7
a / x
a + null
a > b
a = b and p
p or null
not p
"my col"
s || '-' || a
concat(s, a, null, p)
concat_ws('|', s, null, a, u)
cast(a as double)
cast(x * 10 as string)
cast(a as string)
cast(p as int)
cast(b as boolean)
cast(u || '' as string)
try_cast(u as int)
try_cast(s as double)
try_cast(a as tinyint)
b::double
upper(s)
lower(s)
initcap(s)
length(s)
octet_length(s)
bit_length(s)
btrim(u)
ltrim(u)
rtrim(u)
btrim(s, 'Heo')
substr(s, 2)
substr(s, 0, 3)
substr(s, -1, 4)
left(s, 2)
left(s, -2)
right(s, 3)
right(s, -3)
lpad(s, 7, '*#')
rpad(s, 7)
lpad(s, b)
replace(s, 'l', 'LL')
replace(s, '', '-')
reverse(s)
repeat(s, b)
strpos(s, 'l')
split_part(s, '.', 2)
split_part(s, '.', -1)
ascii(s)
chr(b + 64)
translate(s, 'elo', 'ip')
to_hex(a)
levenshtein(s, u)
find_in_set(u, 'q,x,hello')
substr_index(s, '.', 1)
regexp_replace(s, '[aeiou]', '<$0>', 'g')
regexp_replace(s, '([a-z])([a-z])', '\\2\\1')
regexp_count(s, 'l')
coalesce(a, b, 0)
coalesce(s, u)
nullif(a, b)
nvl(x, 0.0)
nvl2(a, 1, 2)
greatest(a, b)
least(a, b, 5)
greatest(x, 2.0)
least(s, u)
abs(x)
abs(b)
ceil(x)
floor(-x)
round(x)
round(x * 1.37, 1)
round(b * 7, -1)
trunc(x * 1.37, 1)
sqrt(b)
power(b, 2)
power(x, 0.5)
exp(b)
ln(b)
log(b)
log(2, b)
log2(b)
log10(b)
signum(x)
isnan(x)
iszero(x)
nanvl(x, 7.0)
sin(b)
cos(b)
tan(b)
cot(b)
asin(1.0 / b)
acos(1.0 / b)
atan(b)
atan2(b, x)
sinh(b)
cosh(b)
tanh(b)
asinh(b)
acosh(b)
atanh(1.0 / (b + 1))
degrees(b)
radians(b)
cbrt(b)
factorial(b)
gcd(a, b)
lcm(b, 6)
f
f * 1.1
f * f
f + a
f - x
cast(f as string)
cast(x as float)
round(f, 1)
sqrt(abs(f))
greatest(f, 2.0)
coalesce(f, x)
""".strip().splitlines()

REFUSED_WHERE = ["nope = 1", "s = 1.5 + 1", 'u = "hello"', "a +", "nope(a) = 1", "a in ()", "s ~ '('", "a", "s + 1 = 2", "10 / a > 1", "cast(s as int) = 1"]
REFUSED_SELECT = ["nope", "a + s", "lower(a, 1)", "a / 0", "a / a", "cast(s as int)", "cast(x as int)", "chr(-b)", "a +", "case when p then 1 end x"]


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    theirs = lancedb.connect(tmp_path_factory.mktemp("lance")).create_table("t", ROWS)
    db = arterydb.connect(tmp_path_factory.mktemp("artery"))
    logged, stored = db.create_table("logged", ROWS), db.create_table("stored", ROWS)
    stored.optimize()
    return theirs, logged, stored


def same(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return a == b or (a != a and b != b) or math.isclose(a, b, rel_tol=1e-14)
    return type(a) is type(b) and a == b


@pytest.mark.parametrize("text", CONDITIONS)
def test_conditions(tables, text):
    theirs, *ours = [table.search().where(text).select(["id"]).to_arrow()["id"].to_pylist() for table in tables]
    assert ours == [theirs, theirs]


@pytest.mark.parametrize("text", VALUES)
def test_values(tables, text):
    theirs, *ours = [table.search().select({"v": text, "id": "id"}).to_arrow() for table in tables]
    for found in ours:
        assert found.column_names == ["v", "id"]
        # Whole numbers all come out as 64 bits.
        assert found["v"].type == theirs["v"].type or pa.types.is_integer(found["v"].type)
        assert all(map(same, found["v"].to_pylist(), theirs["v"].to_pylist())), (found["v"], theirs["v"])


@pytest.mark.parametrize("text", REFUSED_WHERE)
def test_refused_conditions(tables, text):
    for table in tables:
        with pytest.raises((RuntimeError, ValueError)):
            table.search().where(text).select(["id"]).to_arrow()


@pytest.mark.parametrize("text", REFUSED_SELECT)
def test_refused_values(tables, text):
    for table in tables:
        with pytest.raises((RuntimeError, ValueError)):
            table.search().select({"v": text, "id": "id"}).to_arrow()


def test_expressions_over_a_search(tables):
    def run(table, **columns):
        return table.search([0.0, 1.0]).where("id < 3").select(columns).limit(2).to_list()

    for table in tables:
        rows = run(table, closeness="1 - _distance", again="v", id="id", _distance="_distance")
        assert rows == [{"closeness": 1.0, "again": [0.0, 1.0], "id": i, "_distance": 0.0} for i in (0, 1)]
        assert [row["id"] for row in run(table, id="id + 1")] == [1, 2]


def test_columns_of_any_type_under_another_name(tmp_path):
    rows = pa.table({"id": [1, 2], "at": pa.array([5, None], pa.date32()), "l": [[1], None], "m": [{"a": {"b": 1}, "c": "x"}, None]})
    table = arterydb.connect(tmp_path).create_table("t", rows)
    found = table.search().select({"m": "m", "day": "at", "n": "m.a.b + 1", "list": "l", "inner": "m.a", "m2": "m"}).to_arrow()
    assert found["day"].combine_chunks() == rows["at"].combine_chunks()
    assert found.drop(["day"]).to_pylist() == [
        {"m": m, "n": n, "list": l, "inner": m and m["a"], "m2": m}
        for m, n, l in [({"a": {"b": 1}, "c": "x"}, 2, [1]), (None, None, None)]
    ]


def test_a_deleted_row_cannot_fail_a_query(tmp_path):
    for module in (lancedb, arterydb):
        table = module.connect(tmp_path / module.__name__).create_table("t", ROWS.select(["id", "a"]))
        table.delete("a = 0")
        assert table.count_rows("100 / a > 9") == 2


def test_regular_expressions_give_lists_that_are_not_supported_yet(tables):
    with pytest.raises(ValueError, match="use regexp_like"):
        tables[1].search().select({"v": "regexp_match(s, 'l+')"}).to_arrow()
