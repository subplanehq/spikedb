import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { gzipSync } from "node:zlib";
import * as arterydb from "arterydb-wasm";
import { suite } from "../../node/test/suite.ts";

suite(arterydb as never, (name) => arterydb.connect(name) as never);

const wasm = await readFile(new URL("../dist/arterydb.wasm", import.meta.url));

test("imports only the files JavaScript supplies", async () => {
  const imports = WebAssembly.Module.imports(await WebAssembly.compile(wasm));
  assert.deepEqual(imports.filter((i) => i.module !== "env" || !i.name.startsWith("artery_fs_")), []);
});

test("a database moves between pages as files", async () => {
  await arterydb.init(await WebAssembly.compile(wasm));
  const from = new arterydb.MemoryStorage();
  const db = await arterydb.connect({ uri: "my_db", storage: from });
  const table = await db.createTable("docs", [{ id: 1, vector: [1, 0] }]);
  await table.optimize();
  await table.close();

  const to = new arterydb.MemoryStorage();
  for (const [path, bytes] of from.entries()) to.write(path, bytes);
  const copy = await (await arterydb.connect("my_db", { storage: to })).openTable("docs");
  assert.deepEqual((await copy.search([1, 0]).toArray()).map((row) => row.id), [1]);
  assert.deepEqual(await (await arterydb.connect("my_db")).tableNames(), [], "storages are separate");
});

test("counts versions but keeps only the newest", async () => {
  const table = await (await arterydb.connect("versions")).createTable("t", [{ id: 1 }]);
  assert.equal((await table.add([{ id: 2 }])).version, 2);
  assert.equal((await table.delete("id = 1")).version, 3);
  await table.optimize({ cleanupOlderThan: new Date() });
  assert.equal(await table.version(), 4);
  for (const call of [table.checkout(1), table.restore(1), table.listVersions(), table.tags()]) {
    await assert.rejects(call, { kind: "Unsupported" });
  }
  assert.equal(await table.countRows(), 1);
});

test("rejects single-letter URI schemes as unsupported", async () => {
  await assert.rejects(arterydb.connect("a://bucket/path"), { kind: "Unsupported" });
});

test("the gzipped engine and bundle stay under the budget", async () => {
  const index = await readFile(new URL("../dist/index.js", import.meta.url));
  const total = gzipSync(wasm, { level: 9 }).length + gzipSync(index, { level: 9 }).length;
  assert.ok(total < 150_000, `${total}`);
});

test("says that it has only English stems and stop words", async () => {
  const table = await (await arterydb.connect("languages")).createTable("t", [{ text: "les élèves" }]);
  await assert.rejects(table.createIndex("text", { config: arterydb.Index.fts({ language: "French" }) }), /English/);
  await assert.rejects(table.createIndex("text", { config: arterydb.Index.fts({ baseTokenizer: "icu" }) }), /icu/);
});

test("finds the nearest rows even where a few elements are much larger than the rest", async () => {
  let state = 7;
  const random = () => (state = (state * 48271) % 2147483647) / 2147483647;
  const normal = () => Math.sqrt(-2 * Math.log(random())) * Math.cos(2 * Math.PI * random());
  const rows = Array.from({ length: 2500 }, (_, id) => ({ id, vector: Array.from({ length: 63 }, (_, i) => normal() * (i % 31 === 5 ? 10 : 1) + 0.3) }));
  const dot = (a: number[], b: number[]) => a.reduce((sum, x, i) => sum + x * b[i]!, 0);
  const table = await (await arterydb.connect("recall")).createTable("t", rows);
  await table.createIndex("vector", { config: arterydb.Index.graph({ distanceType: "dot" }) });
  let found = 0;
  for (let i = 0; i < 2500; i += 25) {
    const query = rows[i]!.vector;
    const nearest = new Set(rows.map((row) => [dot(query, row.vector), row.id] as const).sort((a, b) => b[0] - a[0]).slice(0, 10).map(([, id]) => id));
    for (const row of await table.search(query).limit(10).toArray()) if (nearest.has(row.id)) found += 1;
  }
  assert.ok(found >= 940, `${found} of 1000`);
});

test("the size is on record", () => {
  console.log(`arterydb.wasm: ${gzipSync(wasm, { level: 9 }).length} bytes gzipped`);
});

test("branches are not supported in the browser module", async () => {
  const table = await (await arterydb.connect("branches")).createTable("t", [{ id: 1 }]);
  assert.equal(table.currentBranch(), null);
  await assert.rejects(table.branches(), { kind: "Unsupported" });
});
