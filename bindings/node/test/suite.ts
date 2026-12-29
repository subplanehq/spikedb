import assert from "node:assert/strict";
import { test } from "node:test";
import {
  Binary, type DataType, DateDay, DateMillisecond, Decimal, DurationMillisecond, Field, FixedSizeBinary, FixedSizeList, Float16, Float32,
  Int16, Int32, Int64, Int8, List as ArrowList, makeData, Map_ as ArrowMap, Null, RecordBatch, Schema, Struct, Table, tableFromArrays, TimeMicrosecond, TimeSecond,
  TimestampMicrosecond, TimestampNanosecond, TimestampSecond, Uint32, Uint64, Uint8, Utf8,
} from "apache-arrow";
import type * as arterydb from "arterydb";

type Package = Omit<typeof arterydb, "connect">;

const DOCS = [
  { id: 1, text: "memory mapped graph", vector: [1, 0], tag: "systems", ok: true, big: 5n },
  { id: 2, text: "crash recovery memory", vector: [0, 1], tag: "storage", ok: false, big: 6n },
  { id: 3, text: "other words", vector: [1, 1], tag: "systems", ok: true, big: 7n },
];

const close = (a: number, b: number): boolean => Math.abs(a - b) < 1e-5;

/** `connect` opens the database `name`, the same one each time within a run. */
export function suite({
  BooleanQuery, BoostQuery, CombinedFieldsQuery, FullTextQueryType, Index, MatchQuery, MultiMatchQuery, Occur, Operator, PhraseQuery, rerankers, Vector,
}: Package, connect: (name: string) => Promise<arterydb.Connection>): void {
  let count = 0;
  const fresh = () => connect(`db${count++}`);
  const withDocs = async () => {
    const db = await fresh();
    return { db, table: await db.createTable("docs", DOCS) };
  };

  test("returns rows as they went in", async () => {
    const { table } = await withDocs();
    const rows = await table.query().toArray();
    assert.deepEqual(JSON.parse(JSON.stringify(rows.map(({ big, ...row }) => row))), DOCS.map(({ big, ...row }) => row));
    assert.deepEqual(rows.map((row) => row.big), [5n, 6n, 7n]);
    assert.ok(rows[0].vector instanceof Vector);
    assert.deepEqual([...rows[0].vector.toArray()], [1, 0]);
  });

  test("filters of every shape keep the same rows before and after optimize", async () => {
    const db = await fresh();
    type Row = { id: number; tag: string | null; score: number | null; ok: boolean; vector: number[] };
    const rows: Row[] = Array.from({ length: 300 }, (_, id) => ({
      id, tag: id % 7 === 0 ? null : `t${id % 5}`, score: id % 11 === 0 ? null : id / 4, ok: id % 3 === 0, vector: [id % 17, id % 13],
    }));
    type Keep = (row: Row) => boolean | null;
    const parts: [string, Keep][] = [
      ["id = 5", (r) => r.id === 5],
      ["id < 40", (r) => r.id < 40],
      ["id >= 290", (r) => r.id >= 290],
      ["id IN (1, 2, 250, 999)", (r) => [1, 2, 250, 999].includes(r.id)],
      ["id BETWEEN 100 AND 180", (r) => r.id >= 100 && r.id <= 180],
      ["tag = 't3'", (r) => r.tag === null ? null : r.tag === "t3"],
      ["tag IN ('t1', 't4')", (r) => r.tag === null ? null : ["t1", "t4"].includes(r.tag)],
      ["tag LIKE '%2'", (r) => r.tag === null ? null : r.tag.endsWith("2")],
      ["tag IS NULL", (r) => r.tag === null],
      ["score > 60.5", (r) => r.score === null ? null : r.score > 60.5],
      ["ok = true", (r) => r.ok],
    ];
    const not = (a: boolean | null) => (a === null ? null : !a);
    const and = (a: boolean | null, b: boolean | null) => (a === false || b === false ? false : a === null || b === null ? null : true);
    const or = (a: boolean | null, b: boolean | null) => not(and(not(a), not(b)));
    const filters = parts.flatMap(([a, keepA]): [string, Keep][] => [
      [a, keepA],
      [`NOT ${a}`, (row) => not(keepA(row))],
      ...parts.flatMap(([b, keepB]): [string, Keep][] => [
        [`${a} OR ${b}`, (row) => or(keepA(row), keepB(row))],
        [`${a} AND NOT (${b})`, (row) => and(keepA(row), not(keepB(row)))],
      ]),
    ]);

    const table = await db.createTable("filters", rows);
    for (const state of ["logged", "optimized"]) {
      if (state === "optimized") await table.optimize();
      for (const [filter, keep] of filters) {
        const want = rows.filter((row) => keep(row) === true).map((row) => row.id);
        assert.equal(await table.countRows(filter), want.length, `${state}: ${filter}`);
        const found = await table.search([3, 4]).where(filter).select(["id"]).limit(300).toArray();
        assert.deepEqual(found.map((row) => row.id).sort((a, b) => a - b), want, `${state}: ${filter}`);
      }
    }
    await table.delete("id = 5 OR id = 6");
    assert.equal(await table.countRows("id IN (5, 6, 7)"), 1);
  });

  test("searches by vector, nearest first", async () => {
    const { table } = await withDocs();
    const found = await table.search([1, 0]).limit(2).toArray();
    assert.deepEqual(found.map((row) => [row.id, row._distance]), [[1, 0], [3, 1]]);
    assert.ok(!("_rowid" in found[0]));

    const filtered = await table.search(Float32Array.of(1, 0)).where("tag = 'storage'").select(["id"]).toArray();
    assert.deepEqual(filtered, [{ id: 2, _distance: 2 }]);

    const cosine = await table.vectorSearch(Promise.resolve([2, 0])).distanceType("cosine").toArray();
    assert.deepEqual(cosine.map((row) => row.id), [1, 3, 2]);
    assert.ok(close(cosine[1]._distance, 1 - Math.SQRT1_2));
    const dot = await table.search([1, 0]).distanceType("dot").limit(1).toArray();
    assert.equal(dot[0]._distance, 0);
  });

  test("searches by text, and by both at once", async () => {
    const { table } = await withDocs();
    const text = await table.search("memory").select("id").toArray();
    assert.deepEqual(text.map((row) => row.id).sort(), [1, 2]);
    assert.ok(text.every((row) => row._score > 0));
    assert.equal((await table.search("memory", "fts", ["tag"]).toArray()).length, 0);

    const hybrid = () => table.query().fullTextSearch("memory").nearestTo([1, 0]).select(["id"]);
    const fused = await hybrid().rerank(await rerankers.RRFReranker.create()).toArray();
    assert.equal(fused[0].id, 1);
    assert.ok(close(fused[0]._relevance_score, 2 / 61));
    assert.deepEqual(await hybrid().toArray(), fused);
    const weighted = await hybrid().rerank(await rerankers.LinearCombinationReranker.create(1)).toArray();
    assert.equal(weighted[0].id, 1);
  });

  test("selects, renames, limits and skips", async () => {
    const { table } = await withDocs();
    assert.deepEqual(await table.query().select({ x: "id" }).limit(1).toArray(), [{ x: 1 }]);
    assert.deepEqual(await table.query().where("id + 1 = 2 AND upper(tag) IS NOT NULL").select({ b: "id * 2", id: "id + 1", l: "'text'" }).toArray(), [{ b: 2, id: 2, l: "text" }]);
    const [near] = await table.search([1, 0]).select({ closeness: "1 - _distance", vector: "vector" }).limit(1).toArray();
    assert.deepEqual(Object.keys(near), ["closeness", "vector", "_distance"]);
    assert.equal(near.closeness, 1);
    await assert.rejects(table.query().select({ x: "id +" }).toArray(), { kind: "Parse" });
    assert.throws(() => table.query().select({ x: 1 } as never), { kind: "Invalid" });
    assert.throws(() => table.query().select({ _distance: "id" }), { kind: "Invalid" });
    assert.deepEqual(await table.query().select(["id"]).limit(1).offset(1).toArray(), [{ id: 2 }]);
    assert.deepEqual(await table.query().select(["id"]).limit(0).toArray(), []);
    assert.deepEqual((await table.search([1, 0]).offset(1).limit(1).toArray()).map((row) => row.id), [3]);
    const [row] = await table.query().select(["id"]).withRowId().toArray();
    assert.equal(typeof row._rowid, "bigint");
    assert.deepEqual(Object.keys((await table.query().select(["_rowid"]).toArray())[0]), ["_rowid"]);
    await assert.rejects(table.search([1, 0]).limit(0).toArray(), /limit/);
    await assert.rejects(table.query().select(["nope"]).toArray());

    const many = await (await fresh()).createTable("many", Array.from({ length: 30 }, (_, id) => ({ id, vector: [id, 0] })));
    assert.equal((await many.search([0, 0]).toArray()).length, 10);
    assert.equal((await many.query().toArray()).length, 30);
    assert.equal((await many.search([0, 0]).limit(-1).toArray()).length, 30);
  });

  test("works out functions of every kind", async () => {
    const table = await (await connect("functions")).createTable("t", [
      { id: 1, s: "Hello World", x: 2.5, tags: ["a", "b"], at: new Date("2024-02-29T13:45:10.123Z") },
    ]);
    const simple = (value: unknown): unknown => (typeof value === "bigint" ? Number(value) : Array.isArray(value) ? value.map(simple) : value);
    const want: [sql: string, value: unknown][] = [
      ["regexp_match(s, '(l+)o (W)')", ["ll", "W"]],
      ["regexp_like(s, '^h', 'i')", true],
      ["regexp_replace(s, '[aeiou]', '<$0>', 'g')", "H<e>ll<o> W<o>rld"],
      ["regexp_count(s, 'o')", 2],
      ["regexp_instr(s, 'o', 6)", 8],
      ["s ~ '\\bW'", true],
      ["s !~* 'WORLD$'", false],
      ["power(2, 10)", 1024],
      ["exp(0) + cos(0)", 2],
      ["round(ln(x), 3)", 0.916],
      ["initcap('éTÉ and more')", "Été And More"],
      ["lpad(s, 13, '*')", "**Hello World"],
      ["reverse(s)", "dlroW olleH"],
      ["translate(s, 'lo', '01')", "He001 W1r0d"],
      ["to_hex(255)", "ff"],
      ["levenshtein(s, 'Hallo World')", 1],
      ["chr(ascii('é'))", "é"],
      ["gcd(12, 18)", 6],
      ["array_to_string(tags, '-')", "a-b"],
      ["array_position(tags, 'b')", 2],
      ["tags[-1]", "b"],
      ["make_array(id, 7)", [1, 7]],
      ["date_part('week', at)", 9],
      ["date_trunc('month', at)", Date.UTC(2024, 1, 1)],
      ["cast(date '2024-02-29' as string)", "2024-02-29"],
      ["cast(cast(at as date) - date '2024-01-01' as string)", "59"],
    ];
    const [row] = await table.query().select(Object.fromEntries(want.map(([sql], i) => [`v${i}`, sql]))).toArray();
    assert.deepEqual(want.map(([sql], i) => [sql, simple(row![`v${i}`])]), want);
    assert.equal(await table.countRows("regexp_match(s, 'l+') AND tags[1] = 'a' AND sin(x) > 0.5"), 1);
    await assert.rejects(table.countRows("s ~ '('"), /not valid/);
  });

  test("adds, counts and deletes", async () => {
    const { table } = await withDocs();
    assert.deepEqual(await table.add([{ id: 4, vector: [2, 2] }]), { version: 2, numRows: 1 });
    assert.equal(await table.countRows(), 4);
    assert.equal(await table.countRows("tag = 'systems'"), 2);
    const [added] = await table.query().where("id = 4").toArray();
    assert.equal(added.text, null);
    assert.deepEqual(await table.delete("tag = 'systems'"), { version: 3, numDeletedRows: 2 });
    assert.deepEqual((await table.search([1, 0]).toArray()).map((row) => row.id), [2, 4]);
    await table.optimize();
    assert.deepEqual((await table.search([1, 0]).toArray()).map((row) => row.id), [2, 4]);
  });

  test("updates rows", async () => {
    const { table } = await withDocs();
    assert.equal((await table.update({ values: { tag: "new" }, where: "id = 2" })).rowsUpdated, 1);
    assert.equal((await table.update({ values: new Map([["tag", "none"]]), where: "id > 100" })).rowsUpdated, 0);
    const [row] = await table.query().where("tag = 'new'").toArray();
    assert.equal(row.id, 2);
    assert.equal((await table.update({ values: { vector: [9, 9], text: null } })).rowsUpdated, 3);
    assert.deepEqual((await table.query().toArray()).map((r) => [r.text, ...r.vector]), Array(3).fill([null, 9, 9]));
    await assert.rejects(table.update({ values: {} }), { kind: "Invalid" });
    await assert.rejects(table.update({ values: { nope: 1 } }), /nope/);
    assert.equal((await table.update({ valuesSql: { id: "id * 10", tag: "upper(tag)" }, where: "tag = 'new'" })).rowsUpdated, 1);
    assert.equal((await table.query().where("id = 20").toArray())[0].tag, "NEW");
    assert.equal((await table.update({ id: "id + 1" }, { where: "id = 20" })).rowsUpdated, 1);
    assert.equal(await table.countRows("id = 21"), 1);
    await assert.rejects(table.update({ valuesSql: { id: "id +" } }), { kind: "Parse" });
    await assert.rejects(table.update({ values: { id: 1 }, valuesSql: { id: "1" } } as never), { kind: "Invalid" });
  });

  test("merges rows by key", async () => {
    const { table } = await withDocs();
    const upsert = table.mergeInsert("id").whenMatchedUpdateAll().whenNotMatchedInsertAll();
    assert.deepEqual(await upsert.execute([{ id: 2, tag: "new" }, { id: 7, tag: "added", vector: [7, 7] }]), {
      version: 2, numUpdatedRows: 1, numInsertedRows: 1, numDeletedRows: 0,
    });
    const rows = await table.query().toArray();
    assert.equal(rows.length, 4);
    assert.notEqual(rows.find((r) => r.id === 2).text, null);
    assert.equal(rows.find((r) => r.id === 7).text, null);
    const sync = table.mergeInsert(["id"]).whenNotMatchedBySourceDelete({ where: "id < 7" });
    assert.deepEqual(await sync.execute([{ id: 2 }]), { version: 3, numUpdatedRows: 0, numInsertedRows: 0, numDeletedRows: 2 });
    assert.deepEqual((await table.query().toArray()).map((r) => r.id).sort(), [2, 7]);
    const newer = table.mergeInsert("id").whenMatchedUpdateAll({ where: "target.tag = 'new' and source.tag <> 'old'" });
    assert.equal((await newer.execute([{ id: 2, tag: "old" }])).numUpdatedRows, 0);
    assert.equal((await newer.execute([{ id: 2, tag: "newest" }])).numUpdatedRows, 1);
    await assert.rejects(upsert.execute([{ id: 2 }, { id: 2 }]), /ambiguous/i);
    await assert.rejects(table.mergeInsert("id").execute([{ id: 2 }]), { kind: "Invalid" });
    await assert.rejects(table.mergeInsert([]).whenMatchedUpdateAll().execute([{ id: 2 }]), { kind: "Invalid" });
    assert.equal(await table.countRows(), 2);
  });

  test("adds, alters and drops columns", async () => {
    const { table } = await withDocs();
    const before = await table.query().toArray();
    await table.addColumns([{ name: "twice", valueSql: "id * 2" }, { name: "kind", valueSql: "'doc'" }]);
    await table.addColumns(new Field("later", new Int32(), true));
    await table.addColumns(new Schema([new Field("more", new Utf8(), true)]));
    const rows = await table.query().toArray();
    assert.deepEqual(rows.map((r) => r.twice), before.map((r) => r.id * 2));
    assert.deepEqual(rows.map((r) => [r.kind, r.later, r.more]), before.map(() => ["doc", null, null]));
    await table.alterColumns([{ path: "twice", rename: "double", dataType: new Float32() }, { path: "later", rename: "soon" }]);
    await table.alterColumns([{ path: "vector", dataType: new FixedSizeList(2, new Field("item", new Float16(), true)) }]);
    await table.dropColumns(["kind", "more"]);
    const names = (await table.schema()).fields.map((f) => f.name);
    assert.deepEqual(names.slice(-2), ["double", "soon"]);
    assert.equal((await table.schema()).fields.find((f) => f.name === "double")!.type.toString(), "Float32");
    const vectors = async () => (await table.query().toArray()).map((r) => r.vector && [...r.vector]);
    assert.deepEqual(await vectors(), before.map((r) => r.vector && [...r.vector]));
    await table.add([{ id: 9, double: 1 }]);
    assert.equal(await table.countRows("double = 1"), 1);
    await assert.rejects(table.addColumns([{ name: "id", valueSql: "1" }]), { kind: "Invalid" });
    await assert.rejects(table.alterColumns([{ path: "id" }]), { kind: "Invalid" });
    await assert.rejects(table.alterColumns([{ path: "id", dataType: new Utf8() }]), { kind: "Invalid" });
    await assert.rejects(table.dropColumns(["nope"]), /nope/);
  });

  test("keeps answers the same once indexed", async () => {
    const db = await fresh();
    let seed = 7;
    const random = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
    const rows = Array.from({ length: 2000 }, (_, id) => ({
      id, text: `word${id % 50} common`, even: id % 2 === 0, vector: Array.from({ length: 16 }, random),
    }));
    const table = await db.createTable("big", rows);
    const probes = rows.slice(0, 20).map((row) => row.vector);
    const run = () => Promise.all(probes.map(async (v) => (await table.search(v).where("even = true").select(["id"]).toArray()).map((r) => r.id)));
    const exact = await run();
    for (const config of [Index.ivfFlat(), Index.hnswSq({ distanceType: "l2" })]) {
      await table.createIndex("vector", { config });
      const found = await run();
      const hits = exact.flatMap((ids, i) => ids.filter((id) => found[i]!.includes(id))).length;
      assert.ok(hits >= 190, `${hits} of 200 true neighbors`);
    }
    await table.createIndex("vector", { config: Index.graph({ filterColumn: "id" }) });
    assert.deepEqual((await table.search(probes[0]!).where("id = 0").select(["id"]).toArray()).map((r) => r.id), [0]);
    await assert.rejects(table.createIndex("vector", { config: Index.graph({ filterColumn: "nope" }) }), /nope/);
    await table.createIndex("text", { config: Index.fts() });
    assert.equal((await table.search("word7", "fts").limit(100).toArray()).length, 40);
  });

  test("matches other forms of a word, and searches the column that was indexed", async () => {
    const table = await (await fresh()).createTable("t", [
      { id: 1, file: "hr.txt", text: "Refunds at the café" },
      { id: 2, file: "b.txt", text: "HR hires" },
    ]);
    const find = async (words: string) => (await table.search(words, "fts").toArray()).map((row) => row.id).sort();
    assert.deepEqual(await find("refund"), [1]);
    assert.deepEqual(await find("cafe"), [1]);
    assert.deepEqual(await find("the"), []);
    assert.deepEqual(await find("hr"), [1, 2]);
    await table.createIndex("text", { config: Index.fts() });
    assert.deepEqual(await find("hr"), [2]);
    await table.createIndex("text", { config: Index.fts({ stem: false, removeStopWords: false, asciiFolding: false }) });
    assert.deepEqual(await find("refund"), []);
    assert.deepEqual(await find("cafe"), []);
    assert.deepEqual(await find("the"), [1]);
    await table.createIndex("text", { config: Index.fts({ baseTokenizer: "raw", lowercase: false }) });
    assert.deepEqual(await find("HR hires"), [2]);
    await table.createIndex("text", { config: Index.fts({ baseTokenizer: "ngram" }) });
    assert.deepEqual(await find("efun"), [1]);
    await table.createIndex("text", { config: Index.fts({ baseTokenizer: "ngram", ngramMinLength: 1, ngramMaxLength: 2, prefixOnly: true }) });
    assert.deepEqual(await find("he"), [2]);
    await table.createIndex("text", { config: Index.fts({ language: "French", stem: false, removeStopWords: false }) });
    assert.deepEqual(await find("the"), [1]);
    await table.add([{ id: 3, file: "c.ts", text: "readFile2(x)" }]);
    await table.createIndex("text", { config: Index.fts({ baseTokenizer: "code", splitIdentifiers: true, indexOperators: true }) });
    assert.deepEqual(await find("file"), [3]);
    assert.deepEqual(await find("READFILE2"), [3]);
    await assert.rejects(table.createIndex("text", { config: Index.fts({ splitIdentifiers: true }) }), /code/);
    await assert.rejects(table.createIndex("text", { config: Index.fts({ language: "Klingon" }) }), /klingon/);
    assert.throws(() => Index.fts({ baseTokenizer: "jieba" as "raw" }), /jieba/);
  });

  test("searches for phrases, near misses and combinations as LanceDB does", async () => {
    const table = await (await fresh()).createTable("t", [
      { id: 0, text: "the quick brown fox", body: "red" },
      { id: 1, text: "brown quick ox", body: "fox" },
      { id: 2, text: "foxes run", body: "quick quick" },
    ]);
    await assert.rejects(table.search('"quick brown"').toArray(), /positions/);
    await table.createIndex("text", { config: Index.fts({ withPosition: true, customStopWords: ["the"] }) });
    await table.createIndex("body", { config: Index.fts() });
    const find = async (query: arterydb.FullTextQuery | string, columns?: string[]) =>
      (await table.query().fullTextSearch(query, { columns }).toArray()).map((row) => [row.id, Math.round(row._score * 1000) / 1000]);
    const match = (words: string, options?: arterydb.MatchOptions) => new MatchQuery(words, "text", options);
    assert.deepEqual(await find(match("quick fox")), [[0, 0.894], [2, 0.524], [1, 0.447]]);
    assert.deepEqual(await find(match("quick fox", { operator: Operator.And })), [[0, 0.894]]);
    assert.deepEqual(await find(match("quack", { fuzziness: 1 })), [[0, 0.447], [1, 0.447]]);
    assert.deepEqual(await find(match("quack", { fuzziness: 1, prefixLength: 3 })), []);
    assert.deepEqual(await find(new PhraseQuery("quick brown", "text")), [[0, 0.894]]);
    assert.deepEqual(await find('"quick brown"', ["text"]), [[0, 0.894]]);
    assert.deepEqual(await find(new PhraseQuery("quick fox", "text")), []);
    assert.deepEqual(await find(new PhraseQuery("quick fox", "text", { slop: 1 })), [[0, 0.894]]);
    assert.deepEqual(await find(new BoostQuery(match("quick"), match("fox"))), [[1, 0.447], [0, 0.224]]);
    assert.deepEqual(await find(new MultiMatchQuery("quick fox", ["text", "body"], { boosts: [1, 3] })), [[2, 3.547], [1, 3.278], [0, 0.894]]);
    assert.deepEqual(await find("quick fox", ["text", "body"]), [[2, 1.182], [1, 1.093], [0, 0.894]]);
    assert.deepEqual(await find(new BooleanQuery([[Occur.Must, match("quick")], [Occur.MustNot, match("ox")]])), [[0, 0.447]]);
    assert.deepEqual((await table.search(match("run")).toArray()).map((row) => row.id), [2]);
    assert.throws(() => new MultiMatchQuery("a", ["text"], { boosts: [1, 2] }), /boosts/);
    await assert.rejects(find(new BooleanQuery([])), /nothing/);
  });

  test("infers types as LanceDB does, and says why it cannot", async () => {
    const db = await fresh();
    const table = await db.createTable("t", [{ a: 1 }, { a: 2, b: "x", embedding: [1, 2], f: Float32Array.of(1) }]);
    const schema = (await table.schema()).fields.map((f) => `${f.name}: ${f.type}`);
    assert.deepEqual(schema, ["a: Float64", "b: Utf8", "embedding: FixedSizeList[2]<Float32>", "f: FixedSizeList[1]<Float32>"]);
    assert.equal((await table.query().toArray())[0].b, null);

    await assert.rejects(db.createTable("e", []), /At least one record or a schema/);
    await assert.rejects(db.createTable("e", [{ a: null }]), /infer data type for field a/);
    await assert.rejects(db.createTable("e", [{ a: 1 }, { a: "s" }]), /'a' holds numbers, but row 1 has a string/);
    await assert.rejects(db.createTable("e", [{ a: { b: [] } }]), /infer data type for field a\.b/);
    await assert.rejects(db.createTable("e", [{ a: { b: 1 } }, { a: { b: "s" } }]), /'a\.b' holds numbers, but row 1 has a string/);
    await assert.rejects(db.createTable("e", [{ a: new Set() }]), { kind: "Unsupported" });
    await assert.rejects(db.createTable("e", [{ vector: [1, 2] }, { vector: [1] }]), { kind: "Dimension" });
    await assert.rejects(table.add([{ zzz: 1 }]), /Found field not in schema: zzz at row 0/);
    await assert.rejects(table.add([{ embedding: [1, 2, 3] }]), { kind: "Dimension" });
    await assert.rejects(table.add([]), { kind: "Invalid" });
  });

  test("takes and gives Arrow", async () => {
    const db = await fresh();
    const vectors = new FixedSizeList(2, new Field("item", new Float32(), true));
    const schema = new Schema([new Field("id", new Int32()), new Field("s", new Utf8(), true), new Field("vector", vectors, true)]);
    const table = await db.createEmptyTable("t", schema);
    assert.equal(await table.countRows(), 0);
    await table.add([{ id: 1, s: "a", vector: [1, 2] }]);
    await table.add(tableFromArrays({ id: Int32Array.of(2, 3), s: ["b", "c"] }));
    const arrow = await table.toArrow();
    assert.equal(arrow.numRows, 3);
    assert.deepEqual([...arrow.getChild("s")!], ["a", "b", "c"]);
    assert.deepEqual((await table.query().toArray()).map((row) => row.id), [1, 2, 3]);

    const copy = await db.createTable("copy", arrow);
    assert.deepEqual(await copy.query().toArray(), await table.query().toArray());
    const near = await copy.search([1, 2]).limit(1).toArrow();
    assert.deepEqual(near.schema.fields.map((f) => f.name), ["id", "s", "vector", "_distance"]);
    let rows = 0;
    for await (const batch of copy.query()) rows += batch.numRows;
    assert.equal(rows, 3);

    const id = tableFromArrays({ id: Int32Array.of(4) });
    const both = new Schema([...id.schema.fields, ...id.schema.fields]);
    const column = id.getChildAt(0)!.data[0]!;
    const twice = new Table(both, new RecordBatch(both, makeData({ type: new Struct(both.fields), length: 1, children: [column, column] })));
    await assert.rejects(table.add(twice), { kind: "Invalid" });
  });

  test("keeps dates, bytes, lists and objects", async () => {
    const db = await fresh();
    const at = new Date("2026-01-01T00:00:00.123Z");
    const row = {
      id: 1, at, raw: Uint8Array.of(255, 0), tags: ["a", null, "b"], sizes: [1, 2], vector: [1, 2],
      meta: { page: 3, where: { file: "x" } }, parts: [{ n: 1, on: at }, null, { n: 2, on: null }],
    };
    const table = await db.createTable("t", [row, { id: 2, tags: [], meta: { page: null } }]);
    const types = (await table.schema()).fields.map((f) => `${f.name}: ${f.type}`);
    assert.deepEqual(types, [
      "id: Float64", "at: Timestamp<MILLISECOND>", "raw: Binary", "tags: List<Utf8>", "sizes: List<Float64>",
      "vector: FixedSizeList[2]<Float32>", "meta: Struct<{page:Float64, where:Struct<{file:Utf8}>}>",
      "parts: List<Struct<{n:Float64, on:Timestamp<MILLISECOND>}>>",
    ]);
    const plain = (rows: unknown) => JSON.parse(JSON.stringify(rows));
    const time = at.getTime();
    const want = [
      { ...row, at: time, raw: { 0: 255, 1: 0 }, parts: [{ n: 1, on: time }, null, { n: 2, on: null }] },
      { id: 2, at: null, raw: null, tags: [], sizes: null, vector: null, meta: { page: null, where: null }, parts: null },
    ];
    for (let i = 0; i < 2; i++) {
      assert.deepEqual(plain(await table.query().toArray()), plain(want));
      await table.optimize();
    }
    assert.deepEqual((await table.query().where("meta.page = 3").select(["meta.where", "id"]).toArray()), [{ "meta.where": { file: "x" }, id: 1 }]);
    const since = "at > timestamp '2026-01-01' AND at < date '2026-01-02' AND array_has(tags, 'b') AND NOT array_has(tags, 'c')";
    const said = await table.query().where(since).select({ day: "cast(at as date) = date '2026-01-01'", two: "array_has(sizes, 2)", n: "array_length(sizes)" }).toArray();
    assert.deepEqual(said, [{ day: true, two: true, n: 2n }]);
    const [found] = await table.query().limit(1).toArray();
    assert.ok(found.raw instanceof Uint8Array && found.tags.get(1) === null && found.tags.toArray().length === 3);
    await assert.rejects(table.add([{ meta: { nope: 1 } }]), /Found field not in schema: meta\.nope at row 0/);
    await assert.rejects(table.add([{ tags: "a" }]), /'tags' holds lists, but row 0 has a string/);

    const copy = await db.createTable("copy", await table.toArrow());
    assert.deepEqual(plain(await copy.query().toArray()), plain(want));
    assert.equal(String(await copy.schema()), String(await table.schema()));
  });

  test("reads and writes every type a schema can have", async () => {
    const db = await fresh();
    const day = Date.UTC(2026, 0, 1);
    const at = day + 123;
    const cases: [string, DataType, unknown, unknown][] = [
      ["i8", new Int8(), -128, -128],
      ["u32", new Uint32(), 4294967295, 4294967295],
      ["i64", new Int64(), 5n, 5n],
      ["f16", new Float16(), 0.1, 0.0999755859375],
      ["f32", new Float32(), 0.5, 0.5],
      ["day", new DateDay(), new Date(at), day],
      ["before", new DateDay(), new Date(-1), -86_400_000],
      ["ms", new DateMillisecond(), new Date(at), at],
      ["seconds", new TimestampSecond(), new Date(at), day],
      ["micros", new TimestampMicrosecond("UTC"), new Date(at), at],
      ["exact", new TimestampMicrosecond(), 1_767_225_600_123_456n, 1_767_225_600_123.456],
      ["nanos", new TimestampNanosecond(), new Date(at), at],
      ["time", new TimeSecond(), 5, 5],
      ["long", new TimeMicrosecond(), 5n, 5n],
      ["took", new DurationMillisecond(), 5n, 5n],
      ["price", new Decimal(2, 10, 128), "-12.34", "-12.34"],
      ["hash", new FixedSizeBinary(2), Uint8Array.of(1, 2), Uint8Array.of(1, 2)],
      ["none", new Null(), null, null],
    ];
    const schema = new Schema(cases.map(([name, type]) => new Field(name, type, true)));
    const table = await db.createTable("t", [Object.fromEntries(cases.map(([name, , value]) => [name, value])), {}], { schema });
    const nulls = Object.fromEntries(cases.map(([name]) => [name, null]));
    const want = [Object.fromEntries(cases.map(([name, , , back]) => [name, back])), nulls];
    assert.deepEqual(await table.query().toArray(), want);
    assert.equal(String(await table.schema()), String(schema));
    const copy = await db.createTable("copy", await table.query().select(cases.map(([name]) => name).filter((name) => name !== "exact")).toArrow());
    const { exact: _, ...rest } = want[0]!;
    assert.deepEqual((await copy.query().toArray())[0], rest);

    for (const [name, value] of [["i8", 128], ["u32", -1], ["i8", 0.5], ["price", "1.234"], ["price", "123456789.5"], ["hash", Uint8Array.of(1)], ["none", 1], ["micros", "2026"]]) {
      await assert.rejects(table.add([{ [name as string]: value }]), { kind: "Invalid" }, String(name));
    }
  });

  test("creates, lists, reopens and drops tables", async () => {
    const { db, table } = await withDocs();
    await assert.rejects(db.createTable("docs", DOCS), { kind: "Exists", message: "Table 'docs' already exists" });
    await assert.rejects(db.openTable("nope"), { kind: "NotFound" });
    await assert.rejects(db.dropTable("nope"), { kind: "NotFound" });
    for (const name of ["", "a/b", ".."]) await assert.rejects(db.createTable(name, DOCS), { kind: "Invalid" });

    const kept = await db.createTable("docs", DOCS.slice(1), { existOk: true });
    assert.equal(await kept.countRows(), 3);
    const replaced = await db.createTable({ name: "docs", data: DOCS.slice(1), mode: "overwrite" });
    assert.equal(await replaced.countRows(), 2);
    if (table.isOpen()) assert.equal(await table.countRows(), 2);
    else await assert.rejects(table.countRows(), { kind: "Closed", message: "Table docs is closed" });
    await db.createTable("new", DOCS, { mode: "overwrite" });
    await db.dropTable("new");

    await db.createTable("a", DOCS);
    assert.deepEqual(await db.tableNames(), ["a", "docs"]);
    assert.deepEqual(await db.tableNames({ startAfter: "a" }), ["docs"]);
    assert.deepEqual(await db.tableNames({ limit: 1 }), ["a"]);
    for (const limit of [-1, 1.5, NaN, Infinity]) {
      await assert.rejects(db.tableNames({ limit }), { kind: "Invalid" });
    }
    await db.dropAllTables();
    assert.deepEqual(await db.tableNames(), []);
    await db.close();
    await assert.rejects(db.tableNames(), { kind: "Closed", message: "Connection is closed" });
  });

  test("one table may be open many times", async () => {
    const db = await connect("shared");
    const first = await db.createTable("docs", DOCS);
    const again = await Promise.all([db.openTable("docs"), (await connect("shared")).openTable("docs")]);
    await again[0].add([{ id: 9 }]);
    assert.equal(await first.countRows(), 4);
    await first.close();
    await first.close();
    assert.equal(await again[1].countRows(), 4);
    await Promise.all(again.map((table) => table.close()));
    const later = await db.openTable("docs");
    assert.equal(await later.countRows(), 4);
    for (let i = 0; i < 20; i++) {
      const [next] = await Promise.all([db.openTable("docs"), db.openTable("docs").then((t) => t.close())]);
      await next.close();
    }
  });

  test("calls started together all finish", async () => {
    const { table } = await withDocs();
    const adds = Array.from({ length: 20 }, (_, i) => table.add([{ id: 10 + i, vector: [i, i] }]));
    const searches = Array.from({ length: 50 }, () => table.search([1, 0]).limit(1).toArray());
    for (const found of await Promise.all(searches)) assert.equal(found[0].id, 1);
    await Promise.all(adds);
    assert.equal(await table.countRows(), 23);
  });

  test("a table is only replaced by rows that can be stored", async () => {
    const { db } = await withDocs();
    const bad = [{ id: 1, vector: [NaN, 1] }];
    await assert.rejects(db.createTable("docs", bad, { mode: "overwrite" }), { kind: "Invalid" });
    await assert.rejects(db.createTable("docs", [{ _rowid: 1 }], { mode: "overwrite" }), { kind: "Invalid" });
    await assert.rejects(db.createTable("docs", DOCS.slice(1), { mode: "append" as never }), /mode must be/);
    assert.equal(await (await db.openTable("docs")).countRows(), 3);
  });

  test("vectors of bytes compare by how many bits differ", async () => {
    const db = await fresh();
    const table = await db.createTable("t", [
      { id: 1, vector: new Uint8Array([0, 0]) }, { id: 2, vector: new Uint8Array([255, 0]) }, { id: 3, vector: new Uint8Array([1, 0]) },
    ]);
    const kind = (await table.schema()).fields[1]!.type as DataType;
    assert.equal(String(kind), "FixedSizeList[2]<Uint8>");
    for (const query of [table.search([0, 0]), table.vectorSearch(new Uint8Array(2)).distanceType("hamming")]) {
      const rows = await query.limit(3).toArray();
      assert.deepEqual(rows.map((row) => [row.id, Array.from(row.vector), row._distance]), [[1, [0, 0], 0], [3, [1, 0], 1], [2, [255, 0], 8]]);
    }
    await table.add([{ id: 4, vector: [7, 0] }]);
    for (const bad of [256, -1, 0.5]) await assert.rejects(table.add([{ id: 5, vector: [bad, 0] }]), /0 to 255/);
    await assert.rejects(table.search([0.5, 0]).toArray(), /0 to 255/);
    await assert.rejects(table.search([0, 0]).distanceType("l2").toArray(), /hamming/);
    await table.createIndex("vector", { config: Index.ivfFlat({ distanceType: "hamming" }) });
    assert.equal((await table.search([7, 0]).limit(1).toArray())[0]!.id, 4);

    const type = new FixedSizeList(2, new Field("item", new Uint8(), true));
    const empty = await db.createEmptyTable("u", new Schema([new Field("hash", type, true)]));
    await empty.add([{ hash: [9, 8] }]);
    assert.deepEqual(Array.from((await empty.query().toArray())[0]!.hash), [9, 8]);
  });

  test("a table can be replaced by one with other columns, more than once at a time", async () => {
    const { db } = await withDocs();
    const made = await Promise.all([1, 2, 3].map((n) => db.createTable("docs", [{ n }], { mode: "overwrite" })));
    const table = await db.openTable("docs");
    const [row] = await table.query().toArray();
    assert.deepEqual(Object.keys(row), ["n"]);
    await table.add([{ n: 9 }]);
    assert.equal(await table.countRows(), 2);
    for (const one of made) await one.close();
    await table.close();
    await db.dropTable("docs");
  });

  test("text and names come back exactly", async () => {
    const db = await fresh();
    const texts = ["\ufeffstarts with a byte order mark", "nul \0 inside", "", "\u{1f600} e\u0301 日本", "\ufeff"];
    const rows = texts.map((s) => JSON.parse(JSON.stringify({ s, "\ufeffname": 1, 'a "b" `c`': 2 }).replace("{", '{"__proto__": "p", ')));
    const table = await db.createTable("t", rows);
    assert.deepEqual(await table.query().toArray(), rows);
    assert.equal(Object.getOwnPropertyDescriptor((await table.query().toArray())[0], "__proto__")?.value, "p");
  });

  test("refuses calls that TypeScript would, instead of guessing", async () => {
    const { table } = await withDocs();
    for (const rows of [[5], [null], [[1]], undefined, {}, "abc"]) await assert.rejects(table.add(rows as never), { kind: "Invalid" });
    for (const where of [undefined, null, 5]) {
      assert.throws(() => table.query().where(where as never), { kind: "Invalid" });
      await assert.rejects(table.delete(where as never), { kind: "Invalid" });
    }
    for (const columns of [undefined, null, 5]) assert.throws(() => table.query().select(columns as never), { kind: "Invalid" });
    for (const k of [NaN, -1, Infinity]) await assert.rejects(rerankers.RRFReranker.create(k), { kind: "Invalid" });
    for (const weight of [NaN, -0.1, 1.1]) await assert.rejects(rerankers.LinearCombinationReranker.create(weight), { kind: "Invalid" });
    assert.equal(await table.countRows(), 3);
  });

  test("verifies a sound table, indexed or not", async () => {
    const { table } = await withDocs();
    await table.verify();
    await table.optimize();
    await table.verify();
  });

  test("reports what the engine refuses", async () => {
    const { table } = await withDocs();
    await assert.rejects(table.query().where("tag = = 1").toArray(), { kind: "Parse" });
    await assert.rejects(table.search([1, 2, 3]).toArray(), { kind: "Dimension" });
    await assert.rejects(table.delete(" "), { kind: "Invalid" });
    await assert.rejects(table.search([]).toArray(), { kind: "Invalid" });
    await assert.rejects(table.search(["a"] as never).toArray(), { kind: "Invalid" });
    assert.equal(await table.countRows(), 3, "a failed call leaves the table usable");
  });

  test("postfilter, fastSearch, and bypassVectorIndex on vector, fts, and hybrid", async () => {
    const { table } = await withDocs();
    assert.deepEqual(await table.search([1, 0]).limit(1).where("tag = 'storage'").postfilter().toArray(), []);
    assert.deepEqual((await table.search([1, 0]).limit(2).where("tag = 'storage'").postfilter().toArray()).map((r) => r.id), []);
    assert.deepEqual((await table.search([1, 0]).limit(3).where("tag = 'storage'").postfilter().toArray()).map((r) => r.id), [2]);
    assert.deepEqual((await table.search([1, 0]).limit(1).fastSearch().bypassVectorIndex().toArray()).map((r) => r.id), [1]);
    assert.deepEqual(await table.search("memory").limit(2).where("id = 3").postfilter().toArray(), []);
    assert.deepEqual((await table.search("memory").limit(2).where("tag = 'storage'").postfilter().toArray()).map((r) => r.id), [2]);
    assert.deepEqual(await table.query().nearestTo([1, 0]).fullTextSearch("memory").limit(1).where("tag = 'storage'").postfilter().toArray(), []);
    assert.deepEqual((await table.query().nearestTo([1, 0]).fullTextSearch("memory").limit(3).where("tag = 'storage'").postfilter().toArray()).map((r) => r.id), [2]);
  });

  test("distanceRange filters inclusively below and exclusively above and expands limit", async () => {
    const table = await (await fresh()).createTable("range", Array.from({ length: 30 }, (_, id) => ({ id, vector: [id, 0] })));
    const got = await table.search([0, 0]).distanceRange(25, 100).limit(3).toArray();
    assert.deepEqual(got.map((r) => [r.id, r._distance]), [[5, 25], [6, 36], [7, 49]]);
    assert.deepEqual((await table.search([0, 0]).distanceRange(4, 25).limit(5).toArray()).map((r) => r.id), [2, 3, 4]);
    assert.deepEqual((await table.search([0, 0]).distanceRange(4, 25).offset(1).limit(2).toArray()).map((r) => r.id), [3, 4]);
    assert.deepEqual((await table.search([0, 0]).distanceRange(undefined, 9).limit(10).toArray()).map((r) => r.id), [0, 1, 2]);
    assert.deepEqual(await table.search([0, 0]).distanceRange(10000).limit(3).toArray(), []);
    assert.deepEqual(await table.search([0, 0]).distanceRange(4, 4).limit(3).toArray(), []);
    assert.deepEqual((await table.search([0, 0]).distanceRange(25, 100).limit(3).toArrow()).getChild("id")!.toArray(), Float64Array.of(5, 6, 7));
    assert.throws(() => table.query().fullTextSearch("x").nearestTo([0, 0]).distanceRange(0, 10), { kind: "Invalid" });
  });

  test("add with mode overwrite atomically replaces rows", async () => {
    const { db, table } = await withDocs();
    const res = await table.add(DOCS.slice(2), { mode: "overwrite" });
    assert.equal(res.numRows, 1);
    assert.equal(typeof res.version, "number");
    assert.deepEqual((await table.query().select(["id"]).toArray()).map((r) => r.id), [3]);
    assert.equal(await (await db.openTable("docs")).countRows(), 1);
    await assert.rejects(table.add(DOCS, { mode: "bad" as never }), { kind: "Invalid" });
    const empty = await table.add([], { mode: "overwrite" });
    assert.equal(empty.numRows, 0);
    assert.equal(await table.countRows(), 0);
  });

  test("listIndices, waitForIndex, and Index.labelList", async () => {
    const schema = new Schema([
      new Field("id", new Int32(), true),
      new Field("text", new Utf8(), true),
      new Field("vec", new FixedSizeList(2, new Field("item", new Float32(), true)), true),
      new Field("tags", new ArrowList(new Field("item", new Utf8(), true)), true),
      new Field("raw", new Binary(), true),
      new Field("fix", new FixedSizeBinary(4), true),
      new Field("dec", new Decimal(10, 2, 128), true),
      new Field("nil", new Null(), true),
      new Field("meta", new Struct([new Field("a", new Int32(), true)]), true),
      new Field("floats", new ArrowList(new Field("item", new Float32(), true)), true),
      new Field("nested", new ArrowList(new Field("item", new ArrowList(new Field("item", new Int32(), true)), true)), true),
      new Field("vecs", new ArrowList(new Field("item", new FixedSizeList(2, new Field("item", new Float32(), true)), true)), true),
      new Field("blobs", new ArrowList(new Field("item", new Binary(), true)), true),
      new Field("structs", new ArrowList(new Field("item", new Struct([new Field("a", new Int32(), true)]), true)), true),
    ]);
    const table = await (await fresh()).createEmptyTable("idx", schema);
    await table.createIndex("tags", { config: Index.labelList() });
    await table.waitForIndex();
    assert.deepEqual(await table.listIndices(), [
      { name: "id_idx", indexType: "BTree", columns: ["id"] },
      { name: "text_idx", indexType: "FTS", columns: ["text"] },
      { name: "vec_idx", indexType: "Graph", columns: ["vec"] },
      { name: "tags_idx", indexType: "LabelList", columns: ["tags"] },
    ]);
  });

  test("returnScore all returns _rowid, nullable _distance and _score, and _relevance_score", async () => {
    const { table } = await withDocs();
    for (const r of [await rerankers.RRFReranker.create(60, "all"), await rerankers.LinearCombinationReranker.create(0.7, "all")]) {
      const rows = await table.query().nearestTo([1, 0]).fullTextSearch("memory").select(["id"]).rerank(r).toArray();
      const byId = new Map(rows.map((row) => [row.id, row]));
      const both = byId.get(1)!;
      assert.equal(typeof both._rowid, "bigint");
      assert.equal(both._distance, 0);
      assert.ok(typeof both._score === "number" && both._score > 0);
      assert.equal(typeof both._relevance_score, "number");
      const vecOnly = byId.get(3)!;
      assert.equal(typeof vecOnly._rowid, "bigint");
      assert.equal(vecOnly._distance, 1);
      assert.equal(vecOnly._score, null);
      assert.equal(typeof vecOnly._relevance_score, "number");
    }
    const ftsOnlyTable = await (await fresh()).createTable("ftsonly", [
      { id: 1, text: "alpha target", vector: [100, 100] },
      { id: 2, text: "beta", vector: [1, 0] },
      { id: 3, text: "gamma", vector: [1, 0.1] },
    ]);
    const rows = await ftsOnlyTable.query().nearestTo([1, 0]).fullTextSearch("target").limit(1).ef(1).rerank(await rerankers.RRFReranker.create(60, "all")).toArray();
    const ftsOnly = rows.find((r) => r.id === 1);
    if (ftsOnly) {
      assert.equal(ftsOnly._distance, null);
      assert.ok(typeof ftsOnly._score === "number" && ftsOnly._score > 0);
    }
    await assert.rejects(rerankers.RRFReranker.create(60, "bad" as never), { kind: "Invalid" });
    await assert.rejects(rerankers.LinearCombinationReranker.create(0.7, "bad" as never), { kind: "Invalid" });
  });

  test("custom JS rerankers on hybrid, vector, and fts", async () => {
    const { table } = await withDocs();
    const calls: unknown[] = [];
    const custom = {
      async rerankHybrid(query: string, vec: any[], fts: any[]) {
        calls.push(["hybrid", query, vec, fts]);
        return [...fts].sort((a, b) => b.id - a.id).map((r) => ({ ...r, _relevance_score: r._score * 2 }));
      },
      rerankVector(query: string, vec: any[]) {
        calls.push(["vector", query, vec]);
        return [...vec].reverse();
      },
      rerankFts(query: string, fts: any[]) {
        calls.push(["fts", query, fts]);
        return [...fts].sort((a, b) => a.id - b.id);
      },
    };
    const hybrid = await table.query().nearestTo([1, 0]).fullTextSearch("memory").select(["id"]).limit(1).offset(1).rerank(custom).toArray();
    assert.deepEqual(hybrid.map((r) => r.id), [1]);
    assert.equal(calls[0] && (calls[0] as any)[0], "hybrid");
    assert.equal((calls[0] as any)[1], "memory");
    assert.ok((calls[0] as any)[2].every((r: any) => typeof r._rowid === "bigint" && typeof r._distance === "number"));
    assert.ok((calls[0] as any)[3].every((r: any) => typeof r._rowid === "bigint" && typeof r._score === "number"));

    const vec = await table.search([1, 0]).limit(2).offset(0).rerank(custom, "q").toArray();
    assert.deepEqual(vec.map((r) => r.id), [3, 1]);
    assert.equal((calls[1] as any)[1], "q");
    assert.ok((calls[1] as any)[2].every((r: any) => typeof r._rowid === "bigint"));
    await assert.rejects(table.search([1, 0]).rerank(custom).toArray(), { kind: "Invalid" });

    const fts = await table.search("memory").limit(1).offset(1).rerank(custom).toArray();
    assert.deepEqual(fts.map((r) => r.id), [2]);
    assert.equal((calls[2] as any)[1], "memory");
    assert.ok((calls[2] as any)[2].every((r: any) => typeof r._rowid === "bigint" && typeof r._score === "number"));

    await assert.rejects(table.search([1, 0]).rerank({ rerankFts: custom.rerankFts }, "q").toArray(), { kind: "Unsupported" });
    await assert.rejects(table.search([1, 0]).rerank(custom, "q").toArrow(), { kind: "Unsupported" });
  });

  test("custom rerankers see every column, and parent select and postfilter apply after reranking", async () => {
    const { table } = await withDocs();
    const seen: any[][] = [];
    const byTag = {
      rerankVector(_query: string, vec: any[]) {
        seen.push(vec);
        return [...vec].sort((a, b) => String(a.tag).localeCompare(String(b.tag)));
      },
    };
    const rows = await table.search([1, 0]).limit(3).select(["id"]).rerank(byTag, "q").toArray();
    assert.deepEqual(seen[0]!.map((row) => row.id), [1, 3, 2]);
    assert.ok(seen[0]!.every((row) => typeof row.tag === "string" && typeof row.text === "string"));
    assert.deepEqual(rows.map((row) => row.id), [2, 1, 3]);
    assert.ok(rows.every((row) => !("tag" in row) && !("_rowid" in row)));
    const computed = await table.search([1, 0]).limit(2).select({ twice: "id * 2" }).rerank(byTag, "q").toArray();
    assert.ok(computed.every((row) => typeof row.twice === "number" && !("id" in row)));

    const rank = {
      rerankHybrid(_query: string, vec: any[]) {
        return [...vec].sort((a, b) => a.id - b.id);
      },
    };
    const hybrid = () => table.query().nearestTo([1, 0]).fullTextSearch("memory").where("tag = 'storage'").select(["id"]);
    const pre = await hybrid().limit(1).rerank(rank).toArray();
    assert.deepEqual(pre.map((row) => row.id), [2]);
    const miss = await hybrid().limit(1).postfilter().rerank(rank).toArray();
    assert.deepEqual(miss, []);
    const hit = await hybrid().limit(3).postfilter().rerank(rank).toArray();
    assert.deepEqual(hit.map((row) => row.id), [2]);
    const stripped = {
      rerankVector(_query: string, vec: any[]) {
        return vec.map(({ _rowid: _, ...rest }) => rest);
      },
    };
    await assert.rejects(
      table.search([1, 0]).limit(2).where("tag = 'storage'").postfilter().select(["id"]).rerank(stripped, "q").toArray(),
      { kind: "Invalid" },
    );
  });

  test("indexStats reports vector, FTS, BTree, LabelList, and unknown indices before and after optimize", async () => {
    const schema = new Schema([
      new Field("id", new Int32(), true),
      new Field("text", new Utf8(), true),
      new Field("vec", new FixedSizeList(2, new Field("item", new Float32(), true)), true),
      new Field("tags", new ArrowList(new Field("item", new Utf8(), true)), true),
      new Field("raw", new Binary(), true),
      new Field("meta", new Struct([new Field("a", new Int32(), true)]), true),
    ]);
    const table = await (await fresh()).createTable("stats", [
      { id: 1, text: "alpha", vec: [1, 0], tags: ["a"], raw: Uint8Array.of(1), meta: { a: 1 } },
      { id: 2, text: "beta", vec: [0, 1], tags: ["b"], raw: Uint8Array.of(2), meta: { a: 2 } },
      { id: 3, text: "gamma", vec: [1, 1], tags: ["a", "b"], raw: Uint8Array.of(3), meta: { a: 3 } },
    ], { schema });

    assert.deepEqual(await table.indexStats("vec"), {
      numIndexedRows: 0, numUnindexedRows: 3, indexType: "Graph", distanceType: "l2", numIndices: 0,
    });
    assert.deepEqual(await table.indexStats("vec_idx"), {
      numIndexedRows: 0, numUnindexedRows: 3, indexType: "Graph", distanceType: "l2", numIndices: 0,
    });
    assert.deepEqual(await table.indexStats("text"), {
      numIndexedRows: 0, numUnindexedRows: 3, indexType: "FTS", distanceType: null, numIndices: 0,
    });
    assert.deepEqual(await table.indexStats("id_idx"), {
      numIndexedRows: 0, numUnindexedRows: 3, indexType: "BTree", distanceType: null, numIndices: 0,
    });
    assert.deepEqual(await table.indexStats("tags_idx"), {
      numIndexedRows: 0, numUnindexedRows: 3, indexType: "LabelList", distanceType: null, numIndices: 0,
    });
    assert.equal(await table.indexStats("missing"), null);
    assert.equal(await table.indexStats("missing_idx"), null);
    assert.equal(await table.indexStats("raw"), null);
    assert.equal(await table.indexStats("meta"), null);

    await table.createIndex("tags", { config: Index.labelList() });
    assert.deepEqual(await table.indexStats("vec_idx"), {
      numIndexedRows: 3, numUnindexedRows: 0, indexType: "Graph", distanceType: "l2", numIndices: 1,
    });
    await table.optimize();
    assert.deepEqual(await table.indexStats("vec_idx"), {
      numIndexedRows: 3, numUnindexedRows: 0, indexType: "Graph", distanceType: "l2", numIndices: 1,
    });

    await table.add([{ id: 4, text: "delta", vec: [0, 0], tags: [], raw: Uint8Array.of(4), meta: { a: 4 } }]);
    assert.deepEqual(await table.indexStats("vec_idx"), {
      numIndexedRows: 3, numUnindexedRows: 1, indexType: "Graph", distanceType: "l2", numIndices: 1,
    });
    assert.deepEqual(await table.indexStats("text_idx"), {
      numIndexedRows: 3, numUnindexedRows: 1, indexType: "FTS", distanceType: null, numIndices: 1,
    });

    await table.createIndex("vec", { config: Index.graph({ distanceType: "cosine" }) });
    assert.deepEqual(await table.indexStats("vec"), {
      numIndexedRows: 4, numUnindexedRows: 0, indexType: "Graph", distanceType: "cosine", numIndices: 1,
    });
  });

  test("orderBy sorts single/multi-column, asc/desc, nullsFirst, and unranked scans with limit", async () => {
    const table = await (await fresh()).createTable("ord", [
      { id: 3, g: 1, x: null },
      { id: 1, g: 2, x: 10 },
      { id: 4, g: 1, x: 5 },
      { id: 2, g: 2, x: 20 },
    ]);
    assert.deepEqual((await table.query().orderBy("id").limit(2).select(["id"]).toArray()).map((r) => r.id), [1, 2]);
    assert.deepEqual((await table.query().orderBy(["g", "id"]).select(["id"]).toArray()).map((r) => r.id), [3, 4, 1, 2]);
    assert.deepEqual(
      (await table.query().orderBy([{ column: "g", ascending: true }, { column: "id", ascending: false }]).select(["id"]).toArray()).map((r) => r.id),
      [4, 3, 2, 1],
    );
    assert.deepEqual(
      (await table.query().orderBy([{ column: "x", ascending: false, nullsFirst: true }]).select(["x"]).toArray()).map((r) => r.x),
      [null, 20, 10, 5],
    );
    assert.deepEqual(
      (await table.query().orderBy([{ column: "x", ascending: false, nullsFirst: false }]).select(["x"]).toArray()).map((r) => r.x),
      [20, 10, 5, null],
    );
    assert.deepEqual(
      (await table.query().orderBy([{ column: "x", ascending: true, nullsFirst: true }]).limit(2).select(["x"]).toArray()).map((r) => r.x),
      [null, 5],
    );
  });

  test("CombinedFieldsQuery searches across columns with default/custom boosts, AND, and validation", async () => {
    const table = await (await fresh()).createTable("cf", [
      { id: 0, title: "quick brown", body: "fox jumps" },
      { id: 1, title: "quick", body: "red" },
      { id: 2, title: "red", body: "fox fox" },
      { id: 3, title: "unrelated", body: "text" },
    ]);
    await table.createIndex("title", { config: Index.fts() });
    await table.createIndex("body", { config: Index.fts() });

    const qDefault = new CombinedFieldsQuery("quick fox", ["title", "body"]);
    assert.equal(qDefault.queryType(), FullTextQueryType.CombinedFields);
    const defaultRows = await table.search(qDefault).toArray();
    assert.deepEqual(defaultRows.map((r) => r.id).sort(), [0, 1, 2]);
    assert.equal(defaultRows[0].id, 0);

    const qAnd = new CombinedFieldsQuery("quick fox", ["title", "body"], { operator: Operator.And });
    assert.deepEqual((await table.query().fullTextSearch(qAnd).toArray()).map((r) => r.id), [0]);

    const titleHeavy = await table.search(new CombinedFieldsQuery("quick fox", ["title", "body"], { boosts: [5, 1] })).toArray();
    const bodyHeavy = await table.search(new CombinedFieldsQuery("quick fox", ["title", "body"], { boosts: [1, 5] })).toArray();
    const scoreOf = (rows: any[], id: number) => rows.find((r) => r.id === id)._score;
    assert.ok(scoreOf(titleHeavy, 1) > scoreOf(titleHeavy, 2));
    assert.ok(scoreOf(bodyHeavy, 2) > scoreOf(bodyHeavy, 1));

    assert.throws(() => new CombinedFieldsQuery("a", []), { kind: "Invalid" });
    assert.throws(() => new CombinedFieldsQuery("a", ["title", "body"], { boosts: [2] }), { kind: "Invalid" });
    for (const bad of [0.5, 0, -1, NaN, Infinity]) {
      assert.throws(() => new CombinedFieldsQuery("a", ["title"], { boosts: [bad] }), { kind: "Invalid" });
    }
  });

  test("UInt64 preserves unsigned values, orders unsigned, filters, and skips indices", async () => {
    const big = 9223372036854788153n;
    const max = 18446744073709551615n;
    const schema = new Schema([
      new Field("id", new Int32(), false),
      new Field("u", new Uint64(), true),
      new Field("s", new Int64(), true),
    ]);
    const table = await (await fresh()).createTable("u64", [
      { id: 0, u: 0n, s: -1n },
      { id: 1, u: 42n, s: 42n },
      { id: 2, u: big, s: -5n },
      { id: 3, u: max, s: 100n },
      { id: 4, u: null, s: null },
    ], { schema });

    assert.equal(String((await table.schema()).fields[1]!.type), "Uint64");
    assert.deepEqual((await table.query().toArray()).map((r) => r.u), [0n, 42n, big, max, null]);
    assert.deepEqual((await table.listIndices()).map((x) => x.columns[0]), ["id", "s"]);
    assert.equal(await table.indexStats("u"), null);

    await table.optimize();
    assert.equal(await table.indexStats("u_idx"), null);
    assert.deepEqual((await table.query().orderBy("u").select(["id"]).toArray()).map((r) => r.id), [0, 1, 2, 3, 4]);
    assert.deepEqual((await table.query().orderBy([{ column: "u", ascending: false, nullsFirst: false }]).select(["id"]).toArray()).map((r) => r.id), [3, 2, 1, 0, 4]);

    assert.equal(await table.countRows(`u = ${max}`), 1);
    assert.equal(await table.countRows(`u >= ${big}`), 2);
    assert.equal(await table.countRows("u > -1"), 4);
    assert.equal(await table.countRows("u < -1"), 0);
    assert.equal(await table.countRows("u > s"), 3);
    assert.equal(await table.countRows("u = s"), 1);
    assert.equal(await table.countRows(`u IN (0, ${max})`), 2);
    assert.equal(await table.countRows(`u BETWEEN 42 AND ${big}`), 2);
    assert.equal(await table.countRows(`CAST('${max}' AS BIGINT UNSIGNED) = u`), 1);

    const arrow = await table.toArrow();
    assert.equal(String(arrow.schema.fields[1]!.type), "Uint64");
    const copy = await (await fresh()).createTable("u64_copy", arrow);
    assert.deepEqual((await copy.query().toArray()).map((r) => r.u), [0n, 42n, big, max, null]);

    for (const bad of [-1n, max + 1n, -1, 0.5]) {
      await assert.rejects(table.add([{ id: 9, u: bad }]), { kind: "Invalid" });
    }
  });

  test("Map roundtrips Arrow IPC with keysSorted, supports element_at, and skips indices", async () => {
    const entries = (nullable: boolean) => new Field("entries", new Struct([
      new Field("key", new Utf8(), false),
      new Field("value", new Int64(), nullable),
    ]), false);
    const schema = new Schema([
      new Field("id", new Int32(), false),
      new Field("m", new ArrowMap(entries(true), false), true),
      new Field("ms", new ArrowMap(entries(true), true), true),
    ]);
    const table = await (await fresh()).createTable("maps", [
      { id: 0, m: new Map([["a", 1n], ["b", 2n]]), ms: new Map([["a", 10n], ["b", null]]) },
      { id: 1, m: [["a", 5n], ["a", 9n]], ms: [{ key: "k", value: -7n }] },
      { id: 2, m: new Map([["a", null]]), ms: new Map() },
      { id: 3, m: null, ms: null },
    ], { schema });

    assert.deepEqual((await table.listIndices()).map((x) => x.columns[0]), ["id"]);
    assert.equal(await table.indexStats("m"), null);
    assert.equal(await table.indexStats("ms"), null);
    await assert.rejects(table.query().orderBy("m").toArray(), { kind: "Invalid" });

    assert.deepEqual((await table.query().where("element_at(m, 'a')[1] = 1").select(["id"]).toArray()).map((r) => r.id), [0]);
    assert.deepEqual((await table.query().where("array_element(element_at(m, 'a'), 1) = 5").select(["id"]).toArray()).map((r) => r.id), [1]);
    assert.deepEqual((await table.query().where("element_at(m, 'a')[-1] = 9").select(["id"]).toArray()).map((r) => r.id), [1]);
    assert.deepEqual((await table.query().where("array_length(element_at(m, 'a')) = 2").select(["id"]).toArray()).map((r) => r.id), [1]);
    assert.deepEqual((await table.query().where("array_length(element_at(m, 'missing')) = 0").select(["id"]).toArray()).map((r) => r.id), [0, 1, 2]);
    assert.deepEqual((await table.query().where("element_at(m, 'a')[1] IS NULL").select(["id"]).toArray()).map((r) => r.id), [2, 3]);
    assert.deepEqual((await table.query().where("m IS NULL").select(["id"]).toArray()).map((r) => r.id), [3]);

    const arrow = await table.toArrow();
    const mType = arrow.schema.fields[1]!.type as ArrowMap;
    const msType = arrow.schema.fields[2]!.type as ArrowMap;
    assert.equal(mType.typeId, 17);
    assert.equal(mType.keysSorted, false);
    assert.equal(msType.typeId, 17);
    assert.equal(msType.keysSorted, true);

    const copy = await (await fresh()).createTable("maps_copy", arrow);
    assert.deepEqual(await copy.query().toArray(), await table.query().toArray());
    assert.equal((await copy.schema()).fields[2]!.type.keysSorted, true);
  });

  test("Decimal and Binary SQL filters with exact comparisons, hex literals, and CAST", async () => {
    const schema = new Schema([
      new Field("id", new Int32(), false),
      new Field("d", new Decimal(2, 10, 128), true),
      new Field("d4", new Decimal(4, 12, 128), true),
      new Field("b", new Binary(), true),
      new Field("f", new FixedSizeBinary(2), true),
    ]);
    const table = await (await fresh()).createTable("extra_filters", [
      { id: 0, d: "-2.75", d4: "-2.7500", b: Uint8Array.of(), f: Uint8Array.of(0x00, 0x10) },
      { id: 1, d: "0.00", d4: "0.0100", b: Uint8Array.of(0x00, 0x01), f: Uint8Array.of(0x01, 0x02) },
      { id: 2, d: "1.50", d4: "1.5000", b: Uint8Array.of(0x01, 0x02), f: Uint8Array.of(0x0a, 0x0b) },
      { id: 3, d: "10.00", d4: "0.9999", b: Uint8Array.of(0xff), f: Uint8Array.of(0xff, 0x00) },
      { id: 4, d: null, d4: null, b: null, f: null },
    ], { schema });

    assert.deepEqual((await table.query().where("d = 1.50").select(["id"]).toArray()).map((r) => r.id), [2]);
    assert.deepEqual((await table.query().where("d = -2.75").select(["id"]).toArray()).map((r) => r.id), [0]);
    assert.deepEqual((await table.query().where("d = d4").select(["id"]).toArray()).map((r) => r.id), [0, 2]);
    assert.deepEqual((await table.query().where("d = CAST('1.50' AS DECIMAL(10, 2))").select(["id"]).toArray()).map((r) => r.id), [2]);
    assert.deepEqual((await table.query().where("d IS NOT DISTINCT FROM 1.50").select(["id"]).toArray()).map((r) => r.id), [2]);
    assert.deepEqual((await table.query().where("d IS DISTINCT FROM 1.50").select(["id"]).toArray()).map((r) => r.id), [0, 1, 3, 4]);
    assert.equal(await table.countRows("d = 1.50000000000000001"), 0);
    assert.equal(await table.countRows("d < 1.50000000000000001"), 3);
    assert.deepEqual(await table.query().select({ bad: "TRY_CAST('bad' AS DECIMAL(10, 2))" }).limit(1).toArray(), [{ bad: null }]);

    assert.deepEqual((await table.query().where("b = X''").select(["id"]).toArray()).map((r) => r.id), [0]);
    assert.deepEqual((await table.query().where("b = x'0102'").select(["id"]).toArray()).map((r) => r.id), [2]);
    assert.deepEqual((await table.query().where("b > X'0001'").select(["id"]).toArray()).map((r) => r.id), [2, 3]);
    assert.deepEqual((await table.query().where("b IN (X'', X'ff')").select(["id"]).toArray()).map((r) => r.id), [0, 3]);
    assert.deepEqual((await table.query().where("f = X'0102'").select(["id"]).toArray()).map((r) => r.id), [1]);
    assert.deepEqual((await table.query().where("b IS NOT DISTINCT FROM X'0102'").select(["id"]).toArray()).map((r) => r.id), [2]);
    assert.equal(await table.countRows("CAST('hi' AS BINARY) = X'6869'"), 5);
    await assert.rejects(table.countRows("b = X'abc'"), { kind: "Parse" });
  });

  test("alterColumns rescales decimals, widens lists, and checks UInt64 bounds atomically", async () => {
    const schema = new Schema([
      new Field("id", new Int32(), false),
      new Field("price", new Decimal(2, 10, 128), true),
      new Field("nums", new ArrowList(new Field("item", new Int16(), true)), true),
      new Field("u", new Uint64(), true),
    ]);
    const table = await (await fresh()).createTable("alt_w3a", [
      { id: 1, price: "1.50", nums: [-5, null, 300], u: 10n },
      { id: 2, price: "-2.00", nums: [7], u: 9223372036854788153n },
    ], { schema });
    await table.optimize();
    await table.add([{ id: 3, price: "1.25", nums: [9], u: 25n }]);

    await table.alterColumns([{ path: "price", dataType: new Decimal(4, 14, 128) }]);
    assert.equal(await table.countRows("price = 1.50 AND price = 1.5000"), 1);
    const vBefore = await table.version();
    await assert.rejects(table.alterColumns([{ path: "price", dataType: new Decimal(1, 10, 128) }]), { kind: "Invalid" });
    assert.equal(await table.version(), vBefore);

    await table.alterColumns([{ path: "price", dataType: new Decimal(2, 40, 256) }]);
    assert.equal(await table.countRows("price = 1.25"), 1);

    await table.alterColumns([{ path: "nums", dataType: new ArrowList(new Field("item", new Int64(), true)) }]);
    assert.equal(await table.countRows("array_has(nums, 300) AND array_has(nums, -5)"), 1);
    assert.equal(await table.countRows("array_has(nums, 9)"), 1);
    await assert.rejects(table.alterColumns([{ path: "nums", dataType: new ArrowList(new Field("item", new Int8(), true)) }]), { kind: "Invalid" });

    await assert.rejects(table.alterColumns([{ path: "u", dataType: new Int64() }]), { kind: "Invalid" });
    assert.equal(await table.countRows("u = 9223372036854788153"), 1);
  });

  test("alterColumns keeps vector metadata and updates its encoding", async () => {
    const db = await fresh();
    const vector = new FixedSizeList(2, new Field("item", new Float32(), true));
    const schema = new Schema([
      new Field("id", new Int32(), false),
      new Field("vector", vector, true, new Map([["artery.metric", "cosine"], ["artery.encoding", "f32"]])),
    ]);
    const table = await db.createTable("meta", [{ id: 1, vector: [1, 0] }, { id: 2, vector: [0, 1] }], { schema });
    const metadata = async () => (await table.schema()).fields.find((field) => field.name === "vector")!.metadata;
    assert.equal((await metadata()).get("artery.metric"), "cosine");
    assert.equal((await metadata()).get("artery.encoding"), "f32");
    await table.alterColumns([{ path: "vector", dataType: new FixedSizeList(2, new Field("item", new Float16(), true)) }]);
    assert.equal((await metadata()).get("artery.metric"), "cosine");
    assert.equal((await metadata()).get("artery.encoding"), "f16");
    await table.alterColumns([{ path: "vector", dataType: new FixedSizeList(2, new Field("item", new Float32(), true)) }]);
    assert.equal((await metadata()).get("artery.metric"), "cosine");
    assert.equal((await metadata()).get("artery.encoding"), "f32");
    const bytes = new FixedSizeList(2, new Field("item", new Uint8(), true));
    const hashes = await db.createEmptyTable("hash_meta", new Schema([
      new Field("id", new Int32(), false),
      new Field("hash", bytes, true),
    ]));
    await hashes.add([{ id: 1, hash: [1, 2] }]);
    await hashes.alterColumns([{ path: "hash", dataType: bytes }]);
    const hashMeta = (await hashes.schema()).fields.find((field) => field.name === "hash")!.metadata;
    assert.equal(hashMeta.get("artery.metric"), "hamming");
    assert.equal(hashMeta.get("artery.encoding"), "u8");
  });

  test("createIndex optimizes scalar and list columns", async () => {
    const table = await (await fresh()).createTable("scalar_index", [
      { id: 1, tag: "a", tags: ["x"], vector: [1, 0] },
      { id: 2, tag: "b", tags: ["y"], vector: [0, 1] },
    ]);
    assert.equal((await table.indexStats("vector_idx"))!.numIndexedRows, 0);
    await table.createIndex("id");
    assert.deepEqual(await table.indexStats("vector_idx"), {
      numIndexedRows: 2, numUnindexedRows: 0, indexType: "Graph", distanceType: "l2", numIndices: 1,
    });
    const other = await (await fresh()).createTable("list_index", [
      { id: 1, tags: ["x"], vector: [1, 0] },
      { id: 2, tags: ["y"], vector: [0, 1] },
    ]);
    await other.createIndex("tags", { config: Index.labelList() });
    assert.equal((await other.indexStats("vector_idx"))!.numIndexedRows, 2);
  });

  test("enforces non-nullable fields while allowing nullable ones to be missing or null", async () => {
    const schema = new Schema([
      new Field("id", new Int32(), false),
      new Field("tag", new Utf8(), true),
    ]);
    const table = await (await fresh()).createEmptyTable("non_null", schema);
    await table.add([{ id: 1, tag: "a" }, { id: 2, tag: null }]);
    await table.add([{ id: 3, tag: "c" }, { id: 4 }]);
    await assert.rejects(table.add([{ id: null, tag: "x" }]), { kind: "Invalid" });
    await assert.rejects(table.add([{ id: undefined, tag: "x" }]), { kind: "Invalid" });
    await assert.rejects(table.add([{ tag: "missing-id" }]), { kind: "Invalid" });
    await assert.rejects(table.add([{ id: 5, tag: "ok" }, { tag: "no-id" }]), { kind: "Invalid" });
    assert.equal(await table.countRows(), 4);
  });

  test("update evaluates division-by-zero lazily only for matching rows", async () => {
    const { table } = await withDocs();
    const vBefore = await table.version();
    assert.equal((await table.update({ valuesSql: { id: "1 / 0" }, where: "id = 999" })).rowsUpdated, 0);
    assert.equal(await table.version(), vBefore);
    await assert.rejects(table.update({ valuesSql: { id: "1 / 0" }, where: "id = 1" }), { kind: "Invalid" });
    assert.equal(await table.version(), vBefore);
  });
}
