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
  for (const call of [table.checkout(1), table.restore(1), table.listVersions(), (await table.tags()).create("a")]) {
    await assert.rejects(call, { kind: "Unsupported" });
  }
  assert.equal(await table.countRows(), 1);
});

test("says that it has only English stems and stop words", async () => {
  const table = await (await arterydb.connect("languages")).createTable("t", [{ text: "les élèves" }]);
  await assert.rejects(table.createIndex("text", { config: arterydb.Index.fts({ language: "French" }) }), /English/);
  await assert.rejects(table.createIndex("text", { config: arterydb.Index.fts({ baseTokenizer: "icu" }) }), /icu/);
});

test("the size is on record", () => {
  console.log(`arterydb.wasm: ${gzipSync(wasm, { level: 9 }).length} bytes gzipped`);
});
