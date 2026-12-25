import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { Worker } from "node:worker_threads";
import * as arterydb from "arterydb";
import { suite } from "./suite.ts";

const root = mkdtempSync(join(tmpdir(), "arterydb-"));
after(() => {
  try {
    rmSync(root, { recursive: true, force: true });
  } catch (error) {
    // Windows keeps the files of tables that are still open, which some tests leave behind.
    if (process.platform !== "win32") throw error;
  }
});

suite(arterydb, (name) => arterydb.connect(join(root, name)));

test("finds Chinese words by dictionary", async () => {
  const table = await (await arterydb.connect(join(root, "icu"))).createTable("t", [{ text: "南京市长江大桥 foo.bar" }]);
  const count = async (words: string) => (await table.search(words, "fts").toArray()).length;
  await table.createIndex("text", { config: arterydb.Index.fts({ baseTokenizer: "icu" }) });
  assert.deepEqual([await count("长江"), await count("南京"), await count("bar")], [1, 0, 0]);
  await table.createIndex("text", { config: arterydb.Index.fts({ baseTokenizer: "icu/split" }) });
  assert.equal(await count("bar"), 1);
  await table.close();
});

test("goes back to old versions, names them and cleans them up", async () => {
  const db = await arterydb.connect(join(root, "versions"));
  const table = await db.createTable("t", [{ id: 1, vector: [1, 0] }]);
  assert.equal((await table.add([{ id: 2, vector: [0, 1] }])).version, 2);
  assert.equal((await table.delete("id = 1")).version, 3);
  assert.equal((await table.update({ values: { id: 9 } })).version, 4);
  assert.equal((await table.addColumns([{ name: "more", valueSql: "id + 1" }])).version, 5);
  assert.equal((await table.dropColumns(["more"])).version, 6);
  const upsert = table.mergeInsert("id").whenNotMatchedInsertAll();
  assert.equal((await upsert.execute([{ id: 3, vector: [1, 1] }])).version, 7);
  const ids = async (t = table) => (await t.query().toArray()).map((row) => row.id).sort();
  const listed = await table.listVersions();
  assert.deepEqual(listed.map((v) => v.version), [1, 2, 3, 4, 5, 6, 7]);
  assert.ok(listed.every((v) => Math.abs(Date.now() - v.timestamp) < 60_000));

  const other = await db.openTable("t");
  await table.checkout(2);
  assert.deepEqual([await table.version(), await ids(), await ids(other)], [2, [1, 2], [3, 9]]);
  assert.deepEqual((await table.search([1, 0]).limit(1).toArray()).map((row) => row.id), [1]);
  const refused = /cannot be modified when a specific version is checked out/;
  await assert.rejects(table.add([{ id: 5, vector: [1, 1] }]), refused);
  await assert.rejects(table.delete("true"), refused);
  await assert.rejects(table.optimize(), refused);
  await assert.rejects(table.dropColumns(["id"]), refused);
  await assert.rejects(table.createIndex("vector"), refused);
  const tags = await table.tags();
  await tags.create("shown");
  await tags.create("first", 1);
  assert.deepEqual(await tags.list(), { shown: { version: 2 }, first: { version: 1 } });
  // Writes through another table go on meanwhile, and so do reads under way when the version changes.
  await other.add([{ id: 4, vector: [2, 2] }]);
  const reading = ids();
  await table.checkout("first");
  assert.deepEqual([await reading, await ids()], [[1, 2], [1]]);
  await table.checkoutLatest();
  assert.deepEqual(await ids(), [3, 4, 9]);

  await table.restore("shown");
  assert.deepEqual([await table.version(), await ids(), await ids(other)], [9, [1, 2], [1, 2]]);
  await assert.rejects(table.restore(), { kind: "Invalid" });
  await assert.rejects(table.checkout(99), { kind: "NotFound" });
  await assert.rejects(table.checkout("nope"), { kind: "NotFound" });
  await assert.rejects(table.checkout(-1), { kind: "Invalid" });
  await assert.rejects(tags.create("first", 2), { kind: "Exists" });
  await assert.rejects(tags.create("a b", 2), { kind: "Invalid" });
  await tags.update("first", 3);
  assert.equal(await tags.getVersion("first"), 3);
  await tags.delete("shown");
  await assert.rejects(tags.delete("shown"), { kind: "NotFound" });
  await assert.rejects(table.optimize({ cleanupOlderThan: new Date("nope") }), { kind: "Invalid" });
  await table.optimize({ cleanupOlderThan: new Date(0) });
  assert.ok((await table.listVersions()).length > 2);
  await table.optimize({ cleanupOlderThan: new Date(Date.now() + 1000) });
  assert.deepEqual((await table.listVersions()).map((v) => v.version), [3, await table.version()]);
  await table.checkout(3);
  await db.dropTable("t");
  assert.equal(table.isOpen(), false);
  await assert.rejects(ids(), { kind: "Closed" });
});

const ONE_AT_A_TIME = process.platform === "win32" && "one connection at a time has a table open there";

test("a table that another process replaces goes on with its new columns", { skip: ONE_AT_A_TIME }, async () => {
  const at = join(root, "replaced");
  const table = await (await arterydb.connect(at)).createTable("docs", [{ id: 1, vector: [1, 0] }]);
  const script = `
    import { connect } from ${JSON.stringify(new URL("../dist/index.js", import.meta.url).href)};
    await (await connect(process.argv[1])).createTable("docs", [{ name: "a" }], { mode: "overwrite" });`;
  execFileSync(process.execPath, ["--input-type=module", "-e", script, at], { stdio: "pipe" });
  await assert.rejects(table.add([{ id: 2, vector: [0, 1] }]), { kind: "Invalid" });
  await table.add([{ name: "b" }]);
  assert.deepEqual((await table.schema()).fields.map((f) => f.name), ["name"]);
  assert.deepEqual((await table.query().toArray()).map((row) => row.name), ["a", "b"]);
  await table.close();
});

test("tables replaced by other processes are whole for whoever reads and writes them", { skip: ONE_AT_A_TIME }, async () => {
  const at = join(root, "contended");
  const whole = (writer: number) => Array.from({ length: 20 }, (_, i) => ({ id: i, writer, vector: [i, writer] }));
  const table = await (await arterydb.connect(at)).createTable("docs", whole(0));
  const script = `
    import { connect } from ${JSON.stringify(new URL("../dist/index.js", import.meta.url).href)};
    const [, at, writer] = process.argv;
    const db = await connect(at);
    const rows = Array.from({ length: 20 }, (_, i) => ({ id: i, writer: Number(writer), vector: [i, Number(writer)] }));
    for (let i = 0; i < 60; i++) await db.createTable("docs", rows, { mode: "overwrite" });`;
  let running = 2;
  const others = [1, 2].map((writer) =>
    promisify(execFile)(process.execPath, ["--input-type=module", "-e", script, at, String(writer)]).finally(() => running--));
  const read = async () => {
    while (running > 0) {
      const rows = await table.query().limit(1000).toArray();
      const made = rows.filter((row) => row.writer >= 0);
      assert.equal(made.length, 20);
      assert.equal(new Set(made.map((row) => row.writer)).size, 1);
      assert.equal((await table.search([1, 1]).limit(5).toArray()).length, 5);
    }
  };
  const write = async () => {
    while (running > 0) {
      await table.add([{ id: 100, writer: -1, vector: [0, 0] }]);
      await table.optimize();
    }
  };
  await Promise.all([...others, read(), read(), write()]);
  const last = await table.query().limit(1000).toArray();
  assert.equal(last.filter((row) => row.writer > 0).length, 20);
  await table.close();
});

test("another process finds what this one wrote", { skip: ONE_AT_A_TIME }, async () => {
  const db = await arterydb.connect({ uri: pathToFileURL(join(root, "handover")).href });
  const table = await db.createTable("docs", [{ id: 1, vector: [1, 0] }]);
  const script = `
    import { connect } from ${JSON.stringify(new URL("../dist/index.js", import.meta.url).href)};
    const table = await (await connect(process.argv[1])).openTable("docs");
    await table.add([{ id: 2, vector: [0, 1] }]);
    console.log(await table.countRows());`;
  const run = () => execFileSync(process.execPath, ["--input-type=module", "-e", script, join(root, "handover")], { stdio: "pipe" });
  assert.equal(run().toString().trim(), "2");
  assert.equal(await table.countRows(), 2);
  await table.close();
  assert.equal(run().toString().trim(), "3");
  assert.equal(await (await db.openTable("docs")).countRows(), 3);
});

test("calls made together with searches and optimize never see part of a write or lose one", async () => {
  const db = await arterydb.connect(join(root, "together"));
  const batch = (writer: number, n: number) =>
    [0, 1, 2, 3, 4].map((i) => ({ id: writer * 1000 + n * 5 + i, batch: writer * 100 + n, vector: [writer, n, i] }));
  const table = await db.createTable("t", batch(0, 0));
  let writing = true;
  const write = async (writer: number) => {
    for (let n = 0; n < 30; n++) {
      // Not awaited: the count and the delete still come after it.
      const added = table.add(batch(writer, n));
      assert.equal(await table.countRows(`batch = ${writer * 100 + n}`), 5);
      if (n % 3 === 2) assert.equal((await table.delete(`batch = ${writer * 100 + n}`)).numDeletedRows, 5);
      await added;
    }
  };
  const read = async () => {
    while (writing) {
      const seen = new Map<number, number>();
      for (const row of await table.query().select(["batch"]).limit(10_000).toArray()) {
        seen.set(row.batch as number, (seen.get(row.batch as number) ?? 0) + 1);
      }
      assert.ok([...seen.values()].every((count) => count === 5));
    }
  };
  const optimize = async () => {
    while (writing) await table.optimize();
  };
  const others = [read(), read(), optimize()];
  await Promise.all([write(1), write(2), write(3)]).finally(() => (writing = false));
  await Promise.all(others);
  assert.equal(await table.countRows(), 5 * (1 + 3 * 20));
});

test("worker threads share a table", { skip: ONE_AT_A_TIME }, async () => {
  const db = await arterydb.connect(join(root, "workers"));
  const table = await db.createTable("t", [{ id: 0, vector: [0, 0] }]);
  const script = `
    const { workerData } = require("node:worker_threads");
    import(workerData.module).then(async ({ connect }) => {
      const table = await (await connect(workerData.path)).openTable("t");
      for (let i = 0; i < 10; i++) await table.add([{ id: workerData.id * 100 + i, vector: [i, 1] }]);
    });`;
  const module = new URL("../dist/index.js", import.meta.url).href;
  const done = [1, 2, 3].map((id) => new Promise<void>((resolve, reject) => {
    const worker = new Worker(script, { eval: true, workerData: { id, module, path: join(root, "workers") } });
    worker.on("error", reject);
    worker.on("exit", (code) => (code === 0 ? resolve() : reject(new Error(`worker exited with ${code}`))));
  }));
  await Promise.all(done);
  assert.equal(await table.countRows(), 31);
});

test("more calls than threads all get their own answer", async () => {
  const db = await arterydb.connect(join(root, "many"));
  const rows = Array.from({ length: 200 }, (_, id) => ({ id, vector: [id, 1] }));
  const table = await db.createTable("t", rows);
  for (let round = 0; round < 5; round++) {
    const found = await Promise.all(rows.map(({ vector }) => table.search(vector).limit(1).toArray()));
    assert.deepEqual(found.map(([row]) => Number(row.id)), rows.map(({ id }) => id));
    const mixed = await Promise.allSettled(rows.map(({ id }) => table.countRows(id % 2 ? "id < 7" : "no such column = 1")));
    assert(mixed.every((one, id) => (id % 2 ? one.status === "fulfilled" && one.value === 7 : one.status === "rejected")));
  }
});

test("a process or worker may end in the middle of calls", async () => {
  const module = JSON.stringify(new URL("../dist/index.js", import.meta.url).href);
  const start = (path: string): string => `
    const { connect } = await import(${module});
    const db = await connect(${JSON.stringify(join(root, path))});
    const row = (id) => ({ id, vector: Array.from({ length: 64 }, (_, i) => Math.sin(id * i)) });
    const table = await db.createTable("t", Array.from({ length: 3000 }, (_, id) => row(id)));
    const calls = [table.optimize()];
    for (let i = 0; i < 100; i++) calls.push(table.search(row(i).vector).toArray());`;
  const node = (code: string): string =>
    execFileSync(process.execPath, ["--input-type=module", "-e", code], { encoding: "utf8", timeout: 60_000 });
  assert.equal(node(`${start("exits")} console.log("calling"); process.exit(0);`), "calling\n");
  // Calls under way keep a process running, and nothing else does.
  assert.equal(node(`${start("ends")} Promise.all(calls).then(() => console.log("answered"));`), "answered\n");

  const worker = new Worker(`(async () => { ${start("terminated")}
    require("node:worker_threads").parentPort.postMessage("calling"); await Promise.all(calls); })();`, { eval: true });
  await new Promise((resolve, reject) => worker.once("message", resolve).once("error", reject));
  await worker.terminate();
});

test("tables run optimize by themselves, unless told not to", { skip: process.platform === "win32" }, async () => {
  const rows = Array.from({ length: 10_000 }, (_, id) => ({ id, vector: [Math.sin(id), Math.cos(id)] }));
  const versions = [];
  for (const autoOptimize of [undefined, false]) {
    const db = await arterydb.connect(join(root, `tidy-${autoOptimize}`), { autoOptimize });
    const table = await db.createTable("t", rows.slice(0, 10));
    await table.add(rows.slice(10));
    const end = Date.now() + (autoOptimize === false ? 1500 : 30_000);
    while ((await table.version()) === 2 && Date.now() < end) await new Promise((next) => setTimeout(next, 20));
    versions.push(await table.version());
    assert.equal(await table.countRows(), 10_000);
  }
  assert.deepEqual(versions, [3, 2]);
});

test("only opens directories on this machine", async () => {
  await assert.rejects(arterydb.connect("s3://bucket/db"), { kind: "Unsupported" });
});
