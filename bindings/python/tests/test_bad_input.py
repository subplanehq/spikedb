"""Bad input: every case gives a clear error or the right answer, and never a crash.

The random tests are short here. Set ARTERYDB_FUZZ_SECONDS to run each for longer, and
ARTERYDB_FUZZ_SEED to start elsewhere.
"""

import ctypes
import datetime
import math
import os
import random
import struct
import time

import arterydb
import pyarrow as pa
import pytest
from arterydb import _native
from arterydb.query import BooleanQuery, MatchQuery, Occur, PhraseQuery

SECONDS = float(os.environ.get("ARTERYDB_FUZZ_SECONDS", "1"))
SEED = int(os.environ.get("ARTERYDB_FUZZ_SEED", "1"))
VECTOR = pa.list_(pa.float32(), 2)
OK, INVALID, DIMENSION, FILTER, UNSUPPORTED, BAD_HANDLE = 0, 1, 2, 3, 11, 100


def trapped() -> int:
    return _native.library().blood_last_trap_code()


def raw(name: str, *args) -> int:
    """The status of a C call, which must not have trapped."""
    code = getattr(_native.library(), name)(*args)
    assert trapped() == 0, f"{name} trapped with code {trapped()}"
    return code


@pytest.fixture
def db(tmp_path):
    return arterydb.connect(tmp_path)


@pytest.fixture
def table(db):
    vectors = pa.array([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]], VECTOR)
    return db.create_table("t", pa.table({"id": [1, 2, 3], "s": ["a", "b c", None], "v": vectors}))


# The C interface


def test_queries_that_are_not_what_they_should_be(table):
    cases = {
        b"null": INVALID,
        b"[]": INVALID,
        b"[" * 100_000: INVALID,
        b"\xef\xbb\xbf{}": INVALID,
        b'{"text": "\xff"}': INVALID,
        b'{"limit": 1.5}': INVALID,
        b'{"limit": 4294967296}': INVALID,
        b'{"limit": ' + b"1" * 100_000 + b"}": INVALID,
        b'{"vector": []}': DIMENSION,
        b'{"vector": [1e39, 0]}': INVALID,
        b'{"vector": [1, 2], "vector_column": "s"}': INVALID,
        b'{"text": "a", "text_column": "id"}': INVALID,
        b'{"filter": ""}': FILTER,
        b'{"select": ["nope"]}': INVALID,
        b'{"vector": [1, 2], "text": "a", "fusion": {"rrf": {"k": 1e39}}}': INVALID,
        b'{"vector": [1, 2], "limit": 4294967295, "ef": 4294967295}': OK,
        b'{"vector": [1, 2], "limit": 0, "ef": 0}': OK,
        b'{"text": "\\u0000"}': OK,
    }
    with table._shared.use() as handle:
        for query, want in cases.items():
            result = ctypes.c_uint64()
            assert raw("artery_table_search", handle, query, len(query), ctypes.byref(result)) == want, query[:60]
            assert (result.value != 0) == (want == OK)
            if result.value:
                _native.take_table(result.value).validate(full=True)


def test_handles_that_are_not_open(table):
    out = ctypes.c_uint64()
    for handle in (0, 1, 2**64 - 1):
        assert raw("artery_table_count", handle, b"", 0, ctypes.byref(out)) == BAD_HANDLE
        assert raw("artery_table_close", handle) == BAD_HANDLE
        assert raw("artery_disconnect", handle) == BAD_HANDLE
        assert raw("artery_result_free", handle) == BAD_HANDLE


# Names and rows


@pytest.mark.parametrize("name", ["", ".", "..", "../up", "a/b", "a\\b", "a b", "é", "nul\0", "x" * 201])
def test_table_names_that_are_not_file_names(db, name):
    with pytest.raises(ValueError):
        db.create_table(name, [{"a": 1}])
    assert db.table_names() == []


def test_odd_column_names(db):
    names = ["a.b", "a b", "日本", 'say "x"', "it's", "SELECT", "nul\0", "line\n", "x" * 1000, "\ufeff"]
    table = db.create_table("t", [dict.fromkeys(names, 1), dict.fromkeys(names, 2)])
    table.optimize()
    assert table.schema.names == names
    for name in names:
        assert table.search().where(f"`{name}` = 2").select([name]).to_list() == [{name: 2}]
    for name in ("", "_rowid", "_distance", "_score"):
        with pytest.raises(ValueError):
            db.create_table("u", [{name: 1}])


@pytest.mark.parametrize("vector", [[math.nan, 1.0], [math.inf, 1.0], [1e300, 1.0], [None, 1.0], [1.0], [], "ab"])
def test_vectors_that_cannot_be_stored(db, table, vector):
    with pytest.raises(ValueError):
        table.add([{"id": 4, "v": vector}])
    with pytest.raises(ValueError):
        db.create_table("t", pa.table({"v": pa.array([[math.nan, 1.0]], VECTOR)}), mode="overwrite")
    table.optimize()
    assert table.count_rows() == 3


def test_a_value_the_index_cannot_hold_does_not_stop_optimize(table):
    table.create_index(encoding="f16")
    with pytest.raises(ValueError, match="too large for f16"):
        table.add([{"id": 4, "v": [1e5, 1.0]}])
    table.add([{"id": 4, "v": [1.0, 1.0]}])
    table.optimize()
    assert table.count_rows() == 4


def test_empty_tables_answer(db):
    table = db.create_table("t", schema=pa.schema([("id", pa.int64()), ("s", pa.string()), ("v", VECTOR)]))
    for _ in range(2):
        assert table.search([1.0, 2.0]).to_list() == table.search("a").to_list() == table.search().to_list() == []
        assert table.count_rows("id = 1") == 0 and table.delete("true").num_deleted_rows == 0
        table.optimize()
    assert db.create_table("none", schema=pa.schema([])).count_rows() == 0


def test_long_queries_take_time_in_proportion(table):
    words = " ".join(f"w{i}" for i in range(100_000)) + " same" * 100_000
    start = time.monotonic()
    assert table.search(words + " b").select(["id"]).to_list()[0]["id"] == 2
    # Comparing every word to every other took over a minute.
    assert time.monotonic() - start < 20
    assert table.count_rows("id IN (" + ",".join(map(str, range(50_000))) + ")") == 3
    assert table.count_rows("id = 1" + " OR id = 2" * 20_000) == 2
    with pytest.raises(ValueError, match="nested too deeply"):
        table.count_rows("(" * 10_000 + "id = 1" + ")" * 10_000)


# Random input


def test_damaged_arrow_streams(db):
    """Each is refused, or makes a table whose rows are valid and can be indexed."""
    rng = random.Random(SEED)
    out = ctypes.byref
    numbers = [0, 1, 2, 8, 255, 2**31 - 1, 2**31, 2**32 - 8, 2**32 - 1]
    accepted = 0
    end = time.monotonic() + SECONDS
    while time.monotonic() < end:
        n = rng.choice([0, 1, 3, 9, 70])
        maybe = lambda make: [None if rng.random() < 0.2 else make() for _ in range(n)]  # noqa: E731
        rows = pa.table({
            "b": pa.array(maybe(lambda: rng.random() < 0.5), pa.bool_()),
            "i": pa.array(maybe(lambda: rng.randrange(99)), pa.int8()),
            "f": pa.array(maybe(rng.random), pa.float32()),
            "s": pa.array(maybe(lambda: "é" * rng.randrange(5) + "ab c"), pa.string()),
            "l": pa.array(maybe(lambda: "日本 x" * rng.randrange(5)), pa.large_string()),
            "v": pa.array(maybe(lambda: [rng.random(), 1.0]), VECTOR),
        }).select(rng.sample(["b", "i", "f", "s", "l", "v"], 3))
        good = _native.rows(rows)[0].to_pybytes()
        for _ in range(20):
            data = bytearray(good)
            for _ in range(rng.choice([0, 1, 1, 2, 4])):
                at = rng.randrange(len(data))
                kind = rng.randrange(5)
                if kind == 0:
                    data[at] ^= 1 << rng.randrange(8)
                elif kind == 1 and at + 4 < len(data):
                    struct.pack_into("<I", data, at & ~3, rng.choice(numbers))
                elif kind == 2 and at + 8 < len(data):
                    struct.pack_into("<Q", data, at & ~7, rng.choice([*numbers, 2**62, 2**63, 2**64 - 1]))
                elif kind == 3:
                    data[at:at] = data[at : at + rng.randrange(64)]
                elif at > 8:
                    del data[at:]
            data = bytes(data)
            handle, result = ctypes.c_uint64(), ctypes.c_uint64()
            code = raw("artery_create_table", db._db.raw, b"x", 1, data, len(data), out(handle))
            assert code in (OK, INVALID, UNSUPPORTED), (SEED, code)
            if code != OK:
                continue
            accepted += 1
            for _ in range(2):
                assert raw("artery_table_search", handle, b"", 0, out(result)) == OK
                _native.take_table(result.value).validate(full=True)
                assert raw("artery_table_optimize", handle) == OK, _native._last_error(_native.library())
            assert raw("artery_table_close", handle) == OK
            assert raw("artery_drop_table", db._db.raw, b"x", 1) == OK
    assert accepted > 0


TEXTS = ["", "a", "A", "ab", "b%", "a_b", "é", "日本", "😀x", "it's", '"q"', "\\", "a\\b", "x" * 300, "a\0b", "\ufeffa"]
INTS = [0, 1, -1, 2, 5, 2**53, 2**53 + 1, 2**63 - 1, -(2**63)]
FLOATS = [0.0, -0.0, 1.5, -1.5, math.nan, math.inf, -math.inf, 5e-324, 1.7e308, 0.1]
TIMES = [datetime.datetime(*when) for when in [(1970, 1, 1), (1969, 12, 31, 23, 59, 59, 1), (2024, 2, 29), (2024, 2, 29, 12), (1700, 1, 1), (2261, 12, 31)]]
OPERATORS = ["=", "!=", "<>", "<", "<=", ">", ">="]


def random_number(rng: random.Random, depth: int, kind: str = "") -> str:
    """Of one type throughout, because LanceDB refuses `i * 1.5`."""
    kind = kind or rng.choice("if")
    if not depth or rng.random() < 0.3:
        return rng.choice([kind, kind, str(rng.choice([1, 2, -3, 10] if kind == "i" else [1.5, -0.25, 100.0]))])
    inner = lambda: random_number(rng, depth - 1, kind)  # noqa: E731
    choices = [f"{rng.choice(['coalesce', 'nullif', 'greatest', 'least'])}({inner()}, {inner()})"]
    # Nothing that makes a NaN: to LanceDB it is the least or the greatest number, depending on its sign.
    choices += [f"({inner()} {rng.choice('+-*/')} {rng.choice(['3', '-7'] if kind == 'i' else ['1.5', '-0.25'])})"]
    if kind == "i":
        choices += [f"({inner()} {rng.choice('+-*')} {inner()})", f"({inner()} % {rng.choice(['3', '-7'])})"]
        choices += [f"length({random_string(rng, depth - 1)})", f"strpos({random_string(rng, depth - 1)}, 'a')"]
    else:
        choices += [f"{rng.choice(['floor', 'ceil', 'trunc', 'abs', 'round', 'signum'])}({inner()})", "cast(i as double)"]
    return rng.choice(choices)


def random_string(rng: random.Random, depth: int) -> str:
    if not depth or rng.random() < 0.3:
        return rng.choice(["s", "s", "'a'", "'é'", "' b '"])
    inner = lambda: random_string(rng, depth - 1)  # noqa: E731
    return rng.choice([
        f"{rng.choice(['lower', 'upper', 'btrim', 'reverse', 'initcap'])}({inner()})",
        f"{rng.choice(['left', 'right', 'substr'])}({inner()}, {rng.randint(-3, 5)})",
        f"{rng.choice(['lpad', 'rpad'])}({inner()}, {rng.randint(0, 6)}, 'é-')",
        f"({inner()} || {inner()})",
        f"replace({inner()}, 'a', {inner()})",
        f"split_part({inner()}, '_', {rng.choice([1, 2, -1])})",
        f"concat({inner()}, {inner()})",
        "cast(i as string)",
    ])


def random_filter(rng: random.Random, depth: int) -> str:
    shape = rng.random()
    if depth and shape < 0.6:
        inner = random_filter(rng, depth - 1)
        if shape < 0.2:
            return f"NOT {inner}"
        if shape < 0.3:
            return f"({inner})"
        return f"{inner} {rng.choice(['AND', 'OR', 'and'])} {random_filter(rng, depth - 1)}"
    column = rng.choice("ifsbtd")
    maybe_not = rng.choice(["", " NOT"])
    if column == "b":
        return rng.choice(["b", "b = true", "b != true", f"b IS{maybe_not} TRUE", f"b IS{maybe_not} NULL", "true", "false"])

    def literal() -> str:
        if column == "s":
            return "'" + rng.choice(TEXTS[:-2]).replace("'", "''") + "'"
        if column in "td":
            when = rng.choice(TIMES)
            return rng.choice([f"timestamp '{when.isoformat()}'", f"timestamp '{when.isoformat(' ')}Z'", f"date '{when.date().isoformat()}'"])
        return str(rng.choice([*INTS, 1.5, -0.5, ".5", "1e3", "1e19", "-1e400", "9223372036854775808", "9007199254740993"]))

    kind = rng.randrange(9)
    if kind == 0:
        return f"{column} IS{maybe_not} NULL"
    if kind == 1:
        return f"{column}{maybe_not} IN ({', '.join(literal() for _ in range(rng.randint(1, 5)))})"
    if kind == 2:
        return f"{column}{maybe_not} BETWEEN {literal()} AND {literal()}"
    if kind == 3 and column == "s":
        parts = ["%", "_", "a", "b", "x", "é", "日", "\\_", "\\%", "\\\\", "😀", "''"]
        return f"s{maybe_not} LIKE '{''.join(rng.choices(parts, k=rng.randrange(6)))}'"
    if kind == 4:
        return f"{literal()} {rng.choice(OPERATORS)} {column}"
    if kind == 5:
        number = rng.choice("if")
        return f"{random_number(rng, 2, number)} {rng.choice(OPERATORS)} {random_number(rng, 2, number)}"
    if kind == 6:
        return f"{random_string(rng, 2)} {rng.choice(OPERATORS)} {random_string(rng, 2)}"
    if kind == 7:
        return f"({column} IS{maybe_not} DISTINCT FROM {column})"
    return f"{column} {rng.choice(OPERATORS)} {literal()}"


def damage(rng: random.Random, text: str) -> str:
    for _ in range(rng.randint(1, 3)):
        at = rng.randint(0, len(text))
        if rng.random() < 0.5:
            text = text[:at] + text[at + rng.randint(1, 3) :]
        else:
            extra = [*"()'\"`,.-+%_=<>!\\0e9é\0;", " AND ", " NOT ", " IN ", "NULL", "--", "/*"]
            text = text[:at] + rng.choice(extra) + text[at:]
    return text


def test_random_filters(tmp_path, db):
    """The log, segments and a mix keep the same rows, which are LanceDB's where it takes the filter too."""
    rng = random.Random(SEED)
    n = 300
    pick = lambda values: [None if rng.random() < 0.15 else rng.choice(values) for _ in range(n)]  # noqa: E731
    rows = pa.table({
        "k": range(n),
        "i": pa.array(pick(INTS), pa.int64()),
        "f": pa.array(pick(FLOATS), pa.float64()),
        "s": pa.array(pick(TEXTS), pa.string()),
        "b": pa.array(pick([True, False]), pa.bool_()),
        "t": pa.array(pick(TIMES), pa.timestamp("us")),
        "d": pa.array([time and time.date() for time in pick(TIMES)], pa.date32()),
    })
    logged, stored = db.create_table("logged", rows), db.create_table("stored", rows)
    stored.optimize()
    mixed = db.create_table("mixed", rows.slice(0, 200))
    mixed.optimize()
    mixed.add(rows.slice(200))
    try:
        import lancedb
    except ImportError:
        lance = None
    else:
        lance = lancedb.connect(tmp_path / "lance").create_table("t", rows)

    def kept(table, text: str) -> list[int] | None:
        try:
            return sorted(table.search().where(text).select(["k"]).limit(n).to_arrow()["k"].to_pylist())
        except (arterydb.exceptions.FilterError, arterydb.exceptions.InvalidInputError):
            return None
        finally:
            assert trapped() == 0, text

    end = time.monotonic() + SECONDS
    while time.monotonic() < end:
        text = random_filter(rng, 3)
        broken = rng.random() < 0.3
        if broken:
            text = damage(rng, text)
        found = kept(logged, text)
        assert kept(stored, text) == found and kept(mixed, text) == found, (SEED, text)
        assert broken or found is not None, (SEED, text)
        # LanceDB takes `x NOT IN (..) OR x NOT IN (..)` to be true for nulls, so leave out what joins them.
        if lance is not None and not broken and text.count(" IN ") < 2:
            theirs = lance.search().where(text).select(["k"]).limit(n).to_arrow()["k"].to_pylist()
            assert sorted(theirs) == found, (SEED, text)


def test_random_text_queries(db):
    """The log and a segment give the same rows and scores, whatever the characters."""
    rng = random.Random(SEED)
    words = ["a", "the", "Rust", "RUST", "rüst", "e\u0301", "日本", "ひら", "한국", "İ", "ß", "Σ", "ς", "😀", "\u0301"]
    words += ["\0", "\ufeff", "\u200b", "x" * 255, "x" * 256, "é" * 128, "a_b", "don't", "\U0010ffff", '"a b"', "*", "-a"]

    def text(most: int) -> str:
        if rng.random() < 0.2:
            points = (rng.randrange(0x110000) for _ in range(most))
            return "".join(chr(p) for p in points if not 0xD800 <= p < 0xE000)
        return "".join(rng.choice(words) + rng.choice([" ", "", ",", "\u3000"]) for _ in range(rng.randint(0, most)))

    round = 0
    end = time.monotonic() + SECONDS
    while time.monotonic() < end:
        round += 1
        docs = [None if rng.random() < 0.1 else text(8) for _ in range(rng.choice([1, 5, 127, 129, 1100]))]
        rows = pa.table({"k": range(len(docs)), "s": pa.array(docs, pa.string())})
        logged, stored = (db.create_table(f"{name}{round}", schema=rows.schema) for name in "ls")
        for table in (logged, stored):
            table.create_fts_index("s", with_position=True)
            table.add(rows)
        stored.optimize()
        assert logged.to_arrow()["s"].to_pylist() == stored.to_arrow()["s"].to_pylist() == docs
        for _ in range(20):
            query = text(rng.choice([1, 4, 100]))
            query = rng.choice([
                query, f'"{query}"', PhraseQuery(query, slop=rng.choice([0, 1, 9, 2**32 - 1])),
                MatchQuery(query, operator=rng.choice(["AND", "OR"]), fuzziness=rng.choice([0, 1, 2, 300]), prefix_length=rng.choice([0, 1, 999])),
                BooleanQuery([(rng.choice(list(Occur)), MatchQuery(text(2))), (Occur.SHOULD, MatchQuery(text(1)))]),
            ])
            answers = []
            for table in (logged, stored):
                found = table.search(query, query_type="fts").limit(len(docs)).to_arrow()
                assert trapped() == 0
                answers.append(dict(zip(found["k"].to_pylist(), found["_score"].to_pylist())))
            assert answers[0] == pytest.approx(answers[1], rel=1e-3), (SEED, repr(query))
