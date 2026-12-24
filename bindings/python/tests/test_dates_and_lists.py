"""SQL expressions on dates, times and lists give what the installed LanceDB gives, value by value."""

import datetime as dt

import pyarrow as pa
import pytest

import arterydb

lancedb = pytest.importorskip("lancedb")

TIMES = [dt.datetime(2024, 1, 1), dt.datetime(2024, 2, 29, 13, 45, 10, 123456), None, dt.datetime(1969, 12, 31, 23, 59, 59, 999000)]
DAYS = [time and time.date() for time in TIMES]
SPANS = [dt.timedelta(seconds=5), dt.timedelta(days=2), None, dt.timedelta(0)]

ROWS = pa.table({
    "id": pa.array(range(4), pa.int64()),
    "d": pa.array(DAYS, pa.date32()),
    "d64": pa.array(DAYS, pa.date64()),
    "s": pa.array([time and time.replace(microsecond=0) for time in TIMES], pa.timestamp("s")),
    "ms": pa.array([time and time.replace(microsecond=time.microsecond // 1000 * 1000) for time in TIMES], pa.timestamp("ms")),
    "us": pa.array(TIMES, pa.timestamp("us")),
    "ns": pa.array(TIMES, pa.timestamp("ns")),
    "utc": pa.array(TIMES, pa.timestamp("us", "UTC")),
    "east": pa.array(TIMES, pa.timestamp("us", "+05:30")),
    "paris": pa.array(TIMES, pa.timestamp("us", "Europe/Paris")),
    "t": pa.array([dt.time(1, 2, 3), dt.time(0), None, dt.time(23, 59, 59, 5)], pa.time64("us")),
    "dur": pa.array(SPANS, pa.duration("us")),
    "txt": pa.array(["2024-01-01", "2024-02-29T13:45:10.123456", "x", None]),
    "l": pa.array([["a", "b"], [], None, ["a", None]], pa.list_(pa.string())),
    "li": pa.array([[1, 2], [], None, [3, None]], pa.list_(pa.int64())),
    "lf": pa.array([[1.5, 2], [], None, [3, None]], pa.list_(pa.float32())),
    "l8": pa.array([[1, -2], [], None, [3, None]], pa.list_(pa.int8())),
    "ld": pa.array([DAYS[:2], [], None, [DAYS[3], None]], pa.list_(pa.date32())),
    "lt": pa.array([TIMES[:1], [], None, [TIMES[3], None]], pa.list_(pa.timestamp("ms"))),
    "ll": pa.array([[["a"], []], [], None, [["b", None], None, []]], pa.list_(pa.list_(pa.string()))),
    "ls": pa.array([[{"a": 1}], [], None, [None, {"a": 2}]], pa.list_(pa.struct({"a": pa.int64()}))),
})

CONDITIONS = """
d = date '2024-01-01'
d > DATE '2024-01-01'
d = date '2024-1-1'
d = date '2024-01-01 10:00:00'
d64 = date '2024-01-01'
d64 >= date '2024-01-01'
us > date '2024-01-01'
us >= date '2024-01-01'
us >= timestamp '2024-01-01'
us = timestamp '2024-01-01T00:00:00Z'
us = timestamp '2024-01-01 01:00:00+01:00'
us = timestamp '2024-02-29 13:45:10.123456'
ms = timestamp '2024-02-29 13:45:10.123456'
ms > timestamp '2024-02-29 13:45:10.123'
ms < timestamp '2024-02-29 13:45:10.123456'
ns = timestamp '2024-02-29 13:45:10.123456'
s = timestamp '2024-02-29 13:45:10.123456'
s < timestamp '2024-02-29 13:45:10.5'
utc = timestamp '2024-01-01 00:00:00'
utc = timestamp '2024-01-01T00:00:00Z'
utc = timestamp '2024-01-01 01:00:00+01:00'
paris = timestamp '2024-01-01T00:00:00Z'
utc = date '2024-01-01'
paris = date '2024-01-01'
us IN (timestamp '2024-01-01')
us IN (timestamp '2024-01-01', timestamp '2024-02-29 13:45:10.123456')
d NOT IN (date '2024-01-01')
d BETWEEN date '2024-01-01' AND date '2024-12-31'
us BETWEEN date '2024-01-01' AND date '2024-12-31'
us IS NOT DISTINCT FROM timestamp '2024-01-01'
d IS NULL
d = us
us = ms
us = utc
utc = paris
d = d64
cast(us as date) = date '2024-01-01'
cast(us as bigint) = 1704067200000000
cast('2024-01-01' as date) = d
cast('2024-01-01' as timestamp) = us
us::date = d
d::string = '2024-01-01'
us = to_timestamp('2024-01-01')
d + 1 = date '2024-01-02'
d - date '2024-01-01' = 0
datetime '2024-01-01' = us
date_part('year', d) = 2024
date_trunc('month', us) = timestamp '2024-02-01'
coalesce(d, date '2020-01-01') = date '2020-01-01'
d is distinct from date '2024-01-01'
NOT d = date '2024-01-01'
date '2024-01-01' < date '2024-01-02'
date '2024-01-01' < d
d < date '-0001-01-01'
us > timestamp '1000-01-01'
d > date '9999-12-31'
to_date('2024-01-01') = d
d = timestamp '2024-01-01 10:00:00'
d > timestamp '2024-01-01 10:00:00'
d >= timestamp '2024-01-01 10:00:00'
d < timestamp '2024-01-01 10:00:00'
ms = timestamp '1969-12-31 23:59:59.9985'
ms = timestamp '1969-12-31 23:59:59.9995'
s = timestamp '1970-01-01'
s = ms
s < ms
ns = us
us = date '2024-01-01' + 0
d64 = timestamp '2024-01-01'
t < t
dur > dur
t IS NULL
us = date_trunc('day', us)
us < timestamp '2024-01-01' OR d is null
d = timestamp '2024-01-01T00:00:00+05:00'
d IN (date '2024-01-01', NULL)
d IN (timestamp '2024-01-01 10:00:00', date '2024-02-29')
d = NULL
array_has(l, 'a') IS NULL
array_has(l, NULL)
array_has_any(l, [NULL])
id = array_length(l)
array_has(l,'a')
NOT array_has(l,'a')
array_has(l,'a') OR id = 2
array_has_any(l,['b','z'])
array_has_all(l,['a','b'])
array_length(l) = 1
array_length(l) > 1
cardinality(l) = 0
l[1] = 'a'
l IS NULL
l IS NOT NULL AND id < 9
array_has("l",'a')
regexp_match(txt,'\\d+')
NOT regexp_match(txt,'\\d+')
regexp_match(txt,'\\d+') IS NULL
regexp_match(txt,'\\d+')[1] = '2024'
array_has(['a','x'], txt)
empty(l)
east = timestamp '2024-01-01 05:30:00'
east = timestamp '2024-01-01T00:00:00Z'
east = us
utc = east
array_has(l8, -2)
array_has(ld, date '2024-01-01')
array_length(ls) = 2
array_length(ll) = 2
array_length(ll) = 3
empty(ll)
array_has(lt, timestamp '2024-01-01')
array_has_any(lt, [timestamp '2024-01-01'])
array_has_any(lt, [date '2024-01-01', timestamp '1969-12-31 23:59:59.999'])
array_has_all(ld, [timestamp '2024-01-01'])
array_has_all(ld, [date '2024-01-01', date '2024-02-29'])
""".strip().splitlines()

VALUES = """
d
cast(us as string)
cast(d as string)
cast(ms as string)
cast(s as string)
cast(ns as string)
cast(utc as string)
cast(d64 as string)
cast(t as string)
cast(us as date)
cast(d as timestamp)
cast(us as bigint)
cast(d as bigint)
cast(id as timestamp)
cast(id as date)
try_cast(txt as date)
try_cast(txt as timestamp)
us - us
us - timestamp '2023-12-31'
d - date '2023-12-31'
coalesce(d, date '2020-01-01')
greatest(d, date '2020-01-01')
nullif(d, date '2024-01-01')
us > date '2024-01-01'
concat('a', d)
length(d)
date_trunc('day', us)
to_unixtime(us)
to_unixtime(d)
from_unixtime(id)
to_date(us)
to_timestamp(id)
to_timestamp(us)
to_timestamp_seconds(id)
to_timestamp_millis(id)
to_timestamp_micros(id)
array_length(l)
array_has(l,'a')
list_contains(l,'a')
array_has(l,NULL)
array_has(li,1)
array_has(li,1.0)
array_has(li,1.5)
array_has(lf,1.5)
array_has(lf,2)
array_has(li,id)
array_has(l,txt)
array_has_any(l,['a','z'])
array_has_all(l,['a','b'])
array_has_any(li,[1,3])
array_has_any(li,[1.5, 3])
array_has_any(l,l)
array_has_all(l, ['a', NULL])
array_has_any(l, [txt, 'b'])
array_has(regexp_match(txt,'\\d+'),'2024')
l[1]
l[0]
l[-1]
l[-2]
l[3]
l[id]
li[1] + 1
l[1] || 'x'
lf[1]
array_element(l,1)
array_position(l,'a')
array_position(li,3)
array_to_string(l,',')
array_to_string(li,'-')
array_to_string(lf,'-')
array_to_string(l,',','?')
empty(l)
regexp_match(txt,'(\\d+)-(\\d+)')
regexp_match(txt,'\\d+')
regexp_match(txt,'\\d+')[1]
regexp_match(txt,'zz')
regexp_match(txt,'(zz)?-(\\d+)')
regexp_match(txt,'')
regexp_match(txt,'()')
regexp_match(txt,'T','i')
make_array(id, 1.5)
make_array(id, id+1)
make_array(d, date '2020-01-01')
make_array(txt, 'a')
us + dur
us - dur
dur + dur
us - d
d - us
us - ms
d - id
d + id
cast(d64 as date)
cast(t as bigint)
cast(dur as bigint)
cast(us as double)
coalesce(d, us)
coalesce(us, ms)
coalesce(s, us)
coalesce(utc, us)
coalesce(us, utc)
coalesce(d, timestamp '2020-01-01 10:00:00')
coalesce(s, timestamp '2020-01-01 10:00:00.5')
greatest(us, ms)
nullif(us, ms)
nvl2(id, d, us)
concat(us, '|', d)
d is null
date_part('year', us)
date_part('year', d)
date_part('quarter', us)
date_part('quarter', d)
date_part('month', us)
date_part('month', d)
date_part('week', us)
date_part('week', d)
date_part('day', us)
date_part('day', d)
date_part('doy', us)
date_part('doy', d)
date_part('dow', us)
date_part('dow', d)
date_part('isodow', us)
date_part('isodow', d)
date_part('isoyear', us)
date_part('isoyear', d)
date_part('hour', us)
date_part('hour', d)
date_part('hour', t)
date_part('minute', us)
date_part('minute', d)
date_part('minute', t)
date_part('second', us)
date_part('second', d)
date_part('second', t)
date_part('millisecond', us)
date_part('millisecond', d)
date_part('millisecond', t)
date_part('microsecond', us)
date_part('microsecond', d)
date_part('microsecond', t)
date_part('nanosecond', us)
date_part('nanosecond', d)
date_part('nanosecond', t)
date_part('epoch', us)
date_part('epoch', d)
date_part('epoch', paris)
date_part('epoch', t)
date_trunc('year', us)
date_trunc('year', d)
date_trunc('quarter', us)
date_trunc('quarter', d)
date_trunc('month', us)
date_trunc('month', d)
date_trunc('week', us)
date_trunc('week', d)
date_trunc('day', d)
date_trunc('hour', us)
date_trunc('hour', d)
date_trunc('minute', us)
date_trunc('minute', d)
date_trunc('second', us)
date_trunc('second', d)
date_trunc('millisecond', us)
date_trunc('millisecond', d)
date_trunc('microsecond', us)
date_trunc('microsecond', d)
cast(east as string)
cast(east as date)
date_part('hour', east)
date_trunc('day', east)
array_length(ls)
l8[2]
ld[1]
array_to_string(l8, ',')
array_has(ld, d)
array_has_any(l8, [3, 9])
array_position(l8, -2)
""".strip().splitlines()

REFUSED = """
d = '2024-01-01'
d = date 'x'
us = '2024-01-01'
d IN ('2024-01-01')
us = 1704067200000000
d = 19723
ns > timestamp '1000-01-01'
d = date '2023-02-29'
us = timestamp '2024-01-01 24:00:00'
us = timestamp '2024-01-01 10:00'
dur = 5
'a' = l
ls[1] = 1
us + 5 = us
d = 'x'
l + 1 = 2
array_has(id, 1)
l[1.5] = 'a'
date 'x' = d
dur > 5
d = dur
t > us
array_has(li, 'x')
empty(id)
date_part('eon', us) = 1
[1, 'x'] is null
""".strip().splitlines()


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    theirs = lancedb.connect(tmp_path_factory.mktemp("lance")).create_table("t", ROWS)
    db = arterydb.connect(tmp_path_factory.mktemp("artery"))
    logged, stored = db.create_table("logged", ROWS), db.create_table("stored", ROWS)
    stored.optimize()
    return theirs, logged, stored


@pytest.mark.parametrize("text", CONDITIONS)
def test_conditions(tables, text):
    theirs, *ours = [table.search().where(text).select(["id"]).to_arrow()["id"].to_pylist() for table in tables]
    assert ours == [theirs, theirs]


@pytest.mark.parametrize("text", VALUES)
def test_values(tables, text):
    theirs, *ours = [table.search().select({"v": text, "id": "id"}).to_arrow()["v"] for table in tables]
    for found in ours:
        # LanceDB gives nanoseconds where dates meet times.
        kinds = (pa.types.is_integer, pa.types.is_timestamp, pa.types.is_duration)
        assert found.type == theirs.type or any(kind(found.type) and kind(theirs.type) for kind in kinds)
        assert found.to_pylist() == theirs.to_pylist()


@pytest.mark.parametrize("text", REFUSED)
def test_refused(tables, text):
    for table in tables:
        with pytest.raises((RuntimeError, ValueError)):
            table.search().where(text).select(["id"]).to_arrow()


def test_named_time_zones_need_an_offset(tables):
    """LanceDB knows the rules of every zone. Here the points in time are known, but not what the clocks showed."""
    for text, why in [
        ("paris = timestamp '2024-01-01 01:00:00'", "offset"),
        ("date_part('hour', paris) = 1", "Europe/Paris"),
        ("cast(paris as string) = ''", "Europe/Paris"),
    ]:
        with pytest.raises(ValueError, match=why):
            tables[1].count_rows(text)
    assert tables[1].count_rows("paris = timestamp '2024-01-01T01:00:00+01:00'") == 1


def test_the_type_of_a_column_that_was_cast(tables):
    found = tables[2].search().select({"day": "cast(id as date)", "n": "cast(d as bigint)", "l": "regexp_match(txt, '(..)-(..)')"}).to_arrow()
    assert found.schema.types == [pa.date32(), pa.int64(), pa.list_(pa.string())]
    assert found["n"].to_pylist() == [19723, 19782, None, -1]


def test_lists_of_a_fixed_length(tmp_path):
    """LanceDB does not store these."""
    rows = pa.table({"pair": pa.array([["a", "b"], ["b", "b"], None, ["c", None]], pa.list_(pa.string(), 2))})
    found = arterydb.connect(tmp_path).create_table("t", rows).search().select({"n": "array_length(pair)", "b": "array_has(pair, 'b')", "last": "pair[-1]"})
    assert found.to_arrow().to_pydict() == {"n": [2, 2, None, 2], "b": [True, True, None, False], "last": ["b", "b", None, None]}
