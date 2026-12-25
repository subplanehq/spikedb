/** The engine's other files: that calls fetch them when they need them, and what happens when they are not there. */
import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { test } from "node:test";
import { Binary, Decimal, Field, FixedSizeBinary, Map_ as ArrowMap, Schema, Struct, Uint64, Utf8, Int64 } from "apache-arrow";
import * as arterydb from "arterydb-wasm";
import { suite } from "../../node/test/suite.ts";

const file = (name: string) => readFile(new URL(`../dist/${name}`, import.meta.url));
const core = await WebAssembly.compile(await file("arterydb.wasm"));
const text = await WebAssembly.compile(await file("arterydb-text.wasm"));
const extras = await WebAssembly.compile(await file("arterydb-extras.wasm"));
const regex = await WebAssembly.compile(await file("arterydb-regex.wasm"));
const all = { text, extras, regex };
await arterydb.init(core, all);

/** A file, but asking the core for its memory under another version's name. */
async function renamed(name: string): Promise<Uint8Array> {
  const bytes = await file(name);
  const version = WebAssembly.Module.imports(extras).find(({ kind }) => kind === "memory")!.name;
  bytes.write("0".repeat(version.length), bytes.indexOf(version));
  return bytes;
}

// Every storage has an engine of its own, so each of these tests starts without the extras.
const storages = new Map<string, arterydb.MemoryStorage>();
suite(arterydb as never, (name) => {
  if (!storages.has(name)) storages.set(name, new arterydb.MemoryStorage());
  return arterydb.connect(name, { storage: storages.get(name)! }) as never;
});

const DOCS = [
  { id: 1, text: "memory mapped graph", vector: [1, 0], tag: "systems" },
  { id: 2, text: "crash recovery memory", vector: [0, 1], tag: "storage" },
  { id: 3, text: "other words", vector: [1, 1], tag: "systems" },
];
const HARD = [{ id: 1, tags: ["a", "b"], at: new Date(5000) }, { id: 2, tags: [], at: new Date(6000) }];

/** A copy of a database with four tables, which no engine has opened. */
async function copy(): Promise<arterydb.MemoryStorage> {
  const to = new arterydb.MemoryStorage();
  for (const [path, bytes] of made.entries()) to.write(path, bytes);
  return to;
}
const made = new arterydb.MemoryStorage();
{
  const db = await arterydb.connect("db", { storage: made });
  await (await db.createTable("docs", DOCS)).close();
  await (await db.createTable("hard", HARD)).close();
  const indexed = await db.createTable("indexed", DOCS);
  await indexed.optimize();
  await indexed.close();
  const placed = await db.createTable("placed", DOCS);
  await placed.createIndex("text", { config: arterydb.Index.fts({ withPosition: true, customStopWords: ["crash"] }) });
  await placed.close();
  const extraSchema = new Schema([
    new Field("id", new Int64(), false),
    new Field("u", new Uint64(), true),
    new Field("d", new Decimal(2, 10, 128), true),
    new Field("b", new Binary(), true),
    new Field("f", new FixedSizeBinary(2), true),
    new Field("m", new ArrowMap(new Field("entries", new Struct<{ key: Utf8; value: Int64 }>([
      new Field("key", new Utf8(), false),
      new Field("value", new Int64(), true),
    ]), false), false), true),
  ]);
  await (await db.createTable("extra", [
    { id: 1n, u: 18446744073709551615n, d: "1.50", b: Uint8Array.of(0x01, 0x02), f: Uint8Array.of(0x0a, 0x0b), m: new Map([["a", 7n]]) },
    { id: 2n, u: 42n, d: "-2.75", b: Uint8Array.of(), f: Uint8Array.of(0x00, 0x01), m: new Map([["b", 9n]]) },
  ], { schema: extraSchema })).close();
}

type Step = (db: arterydb.Connection) => Promise<unknown>;
const rows = async (table: arterydb.Table) => JSON.stringify(await table.query().toArray(), (_, v) => (typeof v === "bigint" ? `${v}n` : v));
const on = (name: string, step: (table: arterydb.Table) => Promise<unknown>): Step => async (db) => step(await db.openTable(name));

const ANEW = "adding and deleting until the log is written anew";

/** Calls that need only the core. */
const PLAIN: Record<string, Step> = {
  "a new table": async (db) => rows(await db.createTable("more", DOCS)),
  "adding rows": on("docs", async (t) => { await t.add([DOCS[0]!]); return rows(t); }),
  "deleting rows": on("docs", async (t) => { await t.delete("id = 2"); return rows(t); }),
  "deleting indexed rows": on("indexed", async (t) => { await t.delete("tag = 'systems'"); return rows(t); }),
  "counting": on("indexed", (t) => t.countRows("tag = 'systems' AND id > 1")),
  "filters without functions": on("indexed", async (t) => {
    const wheres = [
      "id = 2", "id != 2.5", "id > -1 AND NOT id >= 3", "tag LIKE 'sys%'", "tag IS NOT NULL", "text NOT LIKE '%memory%' OR id BETWEEN 1 AND 2",
      "id NOT IN (1, 5)", "(tag = 'systems' OR tag = 'x') AND `id` < 1e3", "true",
    ];
    return Promise.all(wheres.map((where) => t.countRows(where)));
  }),
  "vector search": on("indexed", async (t) => (await t.search([1, 0]).where("tag IN ('systems')").select(["id"]).toArray()).map((r) => r.id)),
  "verifying": on("indexed", (t) => t.verify()),
};
/** Calls that need the text file. */
const TEXT: Record<string, Step> = {
  "text search": on("indexed", async (t) => (await t.search("memories").select(["id"]).toArray()).map((r) => r.id).sort()),
  "hybrid search": on("indexed", async (t) => (await t.query().nearestTo([1, 0]).fullTextSearch("memory").select(["id"]).toArray()).map((r) => r.id)),
  "text search in new rows": on("docs", async (t) => {
    await t.add([{ ...DOCS[0]!, id: 9 }]);
    return (await t.search("Graphs").select(["id"]).toArray()).map((r) => r.id).sort();
  }),
  "text search for no more than stop words": on("docs", (t) => t.search("the of").toArray()),
};
/** Calls that need the extras. */
const RARE: Record<string, Step> = {
  [ANEW]: on("indexed", async (t) => {
    const many = Array.from({ length: 6000 }, (_, i) => ({ ...DOCS[i % 3]!, id: i }));
    for (let round = 0; round < 3; round++) {
      await t.add(many);
      await t.delete("id >= 4");
    }
    return rows(t);
  }),
  "dropping": async (db) => { await db.dropTable("docs"); return db.tableNames(); },
  "adding a column": on("indexed", async (t) => { await t.addColumns([{ name: "twice", valueSql: "id * 2" }]); return rows(t); }),
  "renaming a column": on("docs", async (t) => { await t.alterColumns([{ path: "tag", rename: "label" }]); return rows(t); }),
  "dropping a column": on("indexed", async (t) => { await t.dropColumns(["tag"]); return rows(t); }),
  "updating by an expression": on("docs", async (t) => { await t.update({ valuesSql: { id: "id + 1" } }); return rows(t); }),
  "arithmetic in a filter": on("indexed", (t) => t.countRows("id % 2 = 1")),
  "a function in a filter": on("indexed", (t) => t.countRows("NOT upper(tag) = 'SYSTEMS'")),
  "a cast in a filter": on("docs", (t) => t.countRows("id::string IN ('2', '3')")),
  "ILIKE": on("docs", (t) => t.countRows("tag ILIKE 'SYS%'")),
  "comparing columns": on("docs", (t) => t.countRows("tag = text OR id = 1")),
  "IS TRUE": on("docs", (t) => t.countRows("(id > 1) IS NOT TRUE")),
  "IS DISTINCT FROM": on("docs", (t) => t.countRows("tag IS DISTINCT FROM 'systems'")),
  "constants": on("docs", (t) => t.countRows("1 = 1 AND id = 2")),
  "a date in a filter": on("hard", (t) => t.countRows("at > timestamp '1970-01-01 00:00:05'")),
  "a list in a filter": on("hard", (t) => t.countRows("array_has(tags, 'a')")),
  "a list in a filter once indexed": on("hard", async (t) => {
    await t.optimize();
    return [await t.countRows("array_has(tags, 'a')"), await t.countRows("NOT array_has_all(tags, ['b', 'a'])"), await t.verify()];
  }),
  "deleting by an expression": on("indexed", async (t) => { await t.delete("id + 1 = 3"); return rows(t); }),
  "optimizing": on("docs", async (t) => { await t.optimize(); return rows(t); }),
  "optimizing again": on("indexed", async (t) => { await t.add(DOCS); await t.optimize(); return rows(t); }),
  "an index": on("docs", async (t) => { await t.createIndex("vector", { config: arterydb.Index.graph() }); return rows(t); }),
  "updating": on("indexed", async (t) => [await t.update({ values: { tag: "new" }, where: "id = 2" }), await rows(t)]),
  "merging": on("docs", async (t) => [
    await t.mergeInsert("id").whenMatchedUpdateAll().whenNotMatchedInsertAll().execute([{ ...DOCS[0]!, tag: "x" }, { ...DOCS[1]!, id: 9 }]), await rows(t),
  ]),
  "a phrase": on("placed", async (t) => (await t.search('"mapped graph"').toArray()).map((r) => r.id)),
  "adding to a table with positions": on("placed", async (t) => { await t.add(DOCS); return (await t.search("memory").toArray()).map((r) => r.id).sort(); }),
  "all words": on("indexed", async (t) => (await t.search(new arterydb.MatchQuery("memory graph", "text", { operator: arterydb.Operator.And })).toArray()).map((r) => r.id)),
  "nearly the word": on("docs", async (t) => (await t.search(new arterydb.MatchQuery("grapf", "text", { fuzziness: 1 })).toArray()).map((r) => r.id)),
  "a boolean search": on("docs", async (t) => (await t.search(new arterydb.BooleanQuery([
    [arterydb.Occur.Must, new arterydb.MatchQuery("memory", "text")], [arterydb.Occur.MustNot, new arterydb.MatchQuery("crash", "text")],
  ])).toArray()).map((r) => r.id)),
  "computed columns": on("indexed", (t) => t.query().select({ twice: "id * 2" }).toArray()),
  "replacing a table": async (db) => rows(await db.createTable("docs", [DOCS[2]!], { mode: "overwrite" })),
  "a table with lists": async (db) => rows(await db.createTable("lists", HARD)),
  "opening a table with lists": on("hard", rows),
  "adding dates": async (db) => rows(await db.createTable("dates", [{ at: new Date(7) }])),
  "postfilter": on("indexed", async (t) => [
    await t.search([1, 0]).limit(1).where("tag = 'storage'").postfilter().toArray(),
    (await t.search("memory").limit(2).where("tag = 'storage'").postfilter().toArray()).map((r) => r.id),
    await t.query().nearestTo([1, 0]).fullTextSearch("memory").limit(1).where("tag = 'storage'").postfilter().toArray(),
  ]),
  "returnScore all": on("indexed", async (t) => {
    const r = await arterydb.rerankers.RRFReranker.create(60, "all");
    return (await t.query().nearestTo([1, 0]).fullTextSearch("memory").select(["id"]).rerank(r).toArray())
      .map((row) => [row.id, typeof row._rowid, row._distance, row._score === null, typeof row._relevance_score]);
  }),
  "orderBy": on("indexed", async (t) => (await t.query().orderBy([{ column: "id", ascending: false }]).limit(2).select(["id"]).toArray()).map((r) => r.id)),
  "combined fields": on("indexed", async (t) =>
    (await t.search(new arterydb.CombinedFieldsQuery("memory storage", ["text", "tag"], { operator: arterydb.Operator.And })).select(["id"]).toArray()).map((r) => r.id)),
  "indexStats": on("indexed", (t) => t.indexStats("vector_idx")),
  "UInt64 filter and orderBy": on("extra", async (t) => [
    await t.countRows("u = 18446744073709551615"),
    (await t.query().orderBy("u").select(["id"]).toArray()).map((r) => r.id),
  ]),
  "Map element_at": on("extra", (t) => t.countRows("element_at(m, 'a')[1] = 7")),
  "Decimal and Binary filters": on("extra", async (t) => [
    await t.countRows("d = CAST('1.50' AS DECIMAL(10, 2))"),
    await t.countRows("b = X'0102'"),
    await t.countRows("f = X'0a0b'"),
  ]),
  "array_element": on("hard", (t) => t.countRows("array_element(tags, 1) = 'a'")),
};

/** Calls that need the file for regular expressions. */
const REGEX: Record<string, Step> = {
  "a regular expression in a filter": on("indexed", (t) => t.countRows("tag ~ '^s.*s$'")),
  "regexp_match as a condition": on("docs", (t) => t.countRows("NOT regexp_match(tag, 'ms$')")),
  "a regular expression in a column": on("docs", (t) => t.query().select({ x: "regexp_replace(text, '[aeiou]+', '_', 'g')" }).toArray()),
  "updating by a regular expression": on("docs", async (t) => { await t.update({ values: { tag: "new" }, where: "regexp_count(text, 'm') > 1" }); return rows(t); }),
  "deleting by a regular expression": on("indexed", async (t) => { await t.delete("tag !~ 'sys'"); return rows(t); }),
};

const started = async () => arterydb.connect("db", { storage: await copy() });
const ready = async () => {
  const db = await started();
  await (await db.openTable("docs")).query().select({ x: "regexp_count(tag, 's')" }).toArray();
  return db;
};

for (const [name, step] of Object.entries({ ...PLAIN, ...TEXT, ...RARE, ...REGEX })) {
  test(`${name}: the same whether the other files are there or not`, async () => {
    assert.deepEqual(await step(await started()), await step(await ready()));
  });
}

const BAD: Record<string, [source: (name: string) => arterydb.ModuleSource | Promise<Uint8Array>, why: RegExp]> = {
  "missing": [(name) => new URL(`file:///nowhere/${name}`), /nowhere/],
  "damaged": [() => new Uint8Array([1, 2, 3]), /CompileError/],
  "another file": [() => core, /another file/],
  "one of the others": [(name) => (name.includes("text") ? extras : name.includes("extras") ? regex : text), /another file|TypeError/],
  "of another version": [renamed, /LinkError/],
};
for (const [what, [source, why]] of Object.entries(BAD)) {
  for (const name of ["text", "extras", "regex"]) {
    test(`with the ${name} file ${what}, calls that need it say so and change nothing, and the rest work`, async () => {
      const bad = (await source(`arterydb-${name}.wasm`)) as arterydb.ModuleSource;
      // A file is only of use with those before it.
      const [fail, work] = name === "text" ? [{ ...TEXT, ...RARE, ...REGEX }, PLAIN]
        : name === "extras" ? [{ ...RARE, ...REGEX }, { ...PLAIN, ...TEXT }] : [REGEX, { ...PLAIN, ...TEXT, ...RARE }];
      const want: Record<string, unknown> = {};
      for (const [call, step] of Object.entries(work)) want[call] = await step(await started());
      await arterydb.init(core, { ...all, [name]: bad });
      try {
        for (const [call, step] of Object.entries(work)) assert.deepEqual(await step(await started()), want[call], call);
        for (const [call, step] of Object.entries(fail)) {
          const storage = await copy();
          const before = storage.entries();
          const db = await arterydb.connect("db", { storage });
          await assert.rejects(step(db), (error: arterydb.ArteryError) =>
            error.kind === "Io" && error.message.includes(`arterydb-${name}.wasm`) && why.test(error.message), call);
          // These add rows first, which works without the files.
          if (!["optimizing again", "text search in new rows", ANEW].includes(call)) assert.deepEqual(storage.entries(), before, call);
          assert.deepEqual(await db.tableNames(), ["docs", "extra", "hard", "indexed", "placed"], call);
        }
        // Once it can be loaded, the same engine goes on with it.
        const table = await (await started()).openTable("docs");
        await assert.rejects(REGEX["a regular expression in a filter"]!(await started()), { kind: "Io" });
        await arterydb.init(core, all);
        await table.optimize();
        assert.equal(await table.countRows(), 3);
        assert.equal((await table.search("graph").toArray()).length, 1);
      } finally {
        await arterydb.init(core, all);
      }
    });
  }
}

test("a text search does not load the extras", async () => {
  await arterydb.init(core, { ...all, extras: new URL("file:///nowhere") });
  try {
    assert.equal((await (await (await started()).openTable("indexed")).search("graph").toArray()).length, 1);
  } finally {
    await arterydb.init(core, all);
  }
});

test("calls keep their order while a file is on its way", async () => {
  let arrive!: () => void;
  const arrived = new Promise<void>((resolve) => (arrive = resolve));
  const slow = arrived.then(async () => new Response(await file("arterydb-extras.wasm")));
  await arterydb.init(core, { extras: slow });
  try {
    const table = await (await started()).openTable("docs");
    const calls = [
      table.countRows(),
      table.update({ values: { tag: "new" } }),
      table.countRows("tag = 'new'"),
      table.add(DOCS),
      table.update({ values: { tag: "newer" }, where: "id = 1" }),
      table.countRows("tag = 'newer'"),
      table.delete("id > 0"),
      table.countRows(),
    ];
    let done = 0;
    for (const call of calls) void call.then(() => done++);
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(done, 1, "only the first did not need them");
    arrive();
    const answers = await Promise.all(calls);
    assert.deepEqual([0, 1, 2, 4, 5, 7].map((i) => answers[i]), [3, { version: 2, rowsUpdated: 3 }, 3, { version: 4, rowsUpdated: 2 }, 2, 0]);
  } finally {
    await arterydb.init(core, all);
  }
});

test("preload gets every file", async () => {
  let asked = 0;
  const source = Promise.resolve().then(async () => (asked++, new Response(await file("arterydb-extras.wasm"))));
  await arterydb.init(core, { extras: source });
  await arterydb.preload();
  assert.equal(asked, 1);
  assert.equal((await RARE["computed columns"]!(await started()) as unknown[]).length, 3);
  await arterydb.init(core, { extras: new URL("file:///nowhere") });
  await assert.rejects(arterydb.preload(), /nowhere/);
  await arterydb.init(core, all);
});

/** A saved table as other builds left it. */
async function saved(sample: string, table: string): Promise<arterydb.MemoryStorage> {
  const from = new URL(`../../../pkg/engine/samples/${sample}/${table}.artery/`, import.meta.url);
  const to = new arterydb.MemoryStorage();
  for (const name of await readdir(from)) to.write(`db/${table}.artery/${name}`, await readFile(new URL(name, from)));
  return to;
}

test("writes to a table with an old log, also when the extras come late", async () => {
  const storage = await saved("2-rules", "sample");
  await arterydb.init(core, { ...all, extras: new URL("file:///nowhere") });
  try {
    const before = storage.entries();
    const table = await (await arterydb.connect("db", { storage })).openTable("sample");
    const [rows, version] = [await table.countRows(), await table.version()];
    await assert.rejects(table.delete("true"), { kind: "Io" });
    assert.deepEqual([...storage.entries()].map(([path]) => path), [...before].map(([path]) => path));
    await arterydb.init(core, all);
    assert.equal(await table.countRows(), rows);
    assert.equal((await table.delete("true")).version, version + 1);
    assert.equal(await (await (await arterydb.connect("db", { storage })).openTable("sample")).countRows(), 0);
  } finally {
    await arterydb.init(core, all);
  }
});

test("a table with old versions from elsewhere loses them at the next publish", async () => {
  const storage = await saved("versions-2", "docs");
  const files = () => [...storage.entries()].map(([path]) => path).filter((path) => path.includes("wal-"));
  const table = await (await arterydb.connect("db", { storage })).openTable("docs");
  const [rows, version] = [await table.countRows(), await table.version()];
  assert.equal(files().filter((path) => path.endsWith(".log")).length, 4);
  await table.optimize();
  assert.equal(await table.countRows(), rows);
  assert.equal(await table.version(), version + 1);
  await table.close();
  const again = await (await arterydb.connect("db", { storage })).openTable("docs");
  assert.equal(await again.countRows(), rows);
  assert.equal(files().filter((path) => path.endsWith(".log")).length, 1);
});
