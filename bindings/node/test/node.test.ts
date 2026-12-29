import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { Worker } from "node:worker_threads";
import * as arterydb from "arterydb";
import { connectWith } from "../dist/api/connection.js";
import { suite } from "./suite.ts";

const root = mkdtempSync(join(tmpdir(), "arterydb-"));
after(() => {
  try {
    rmSync(root, { recursive: true, force: true });
  } catch (error) {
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
  await assert.rejects(arterydb.connect("http://bucket/db"), { kind: "Unsupported" });
});

test("embedding registry persists metadata, auto-embeds on write, reopens, and searches", async () => {
  const { Field, Int32, Schema, Utf8 } = await import("apache-arrow");
  const registry = arterydb.getRegistry();
  const seen: string[][] = [];

  class KeywordEmbed extends arterydb.EmbeddingFunction<string, { dim: number }> {
    ndims(): number {
      return this.options.dim;
    }
    override async computeSourceEmbeddings(data: string[]): Promise<number[][]> {
      seen.push(data);
      return data.map((s) => this.encode(s));
    }
    override async computeQueryEmbeddings(data: string): Promise<number[]> {
      seen.push([data]);
      return this.encode(data);
    }
    private encode(s: string): number[] {
      const t = s.toLowerCase();
      return [t.includes("cat") ? 1 : 0, t.includes("dog") ? 1 : t.includes("playful") ? 0.5 : 0, ...Array(Math.max(0, this.options.dim - 2)).fill(0)];
    }
  }

  arterydb.register("keyword-test")(KeywordEmbed);
  const fn = registry.get<KeywordEmbed>("keyword-test")!.create({ dim: 2 });
  const schema = arterydb.LanceSchema({
    id: new Field("id", new Int32(), false),
    text: fn.sourceField(new Utf8()),
    vector: fn.vectorField(),
  });

  const db = await arterydb.connect(join(root, "embeddings"));
  const table = await db.createTable("pets", [
    { id: 1, text: "sleepy cat" },
    { id: 2, text: "happy dog" },
    { id: 3, text: "explicit", vector: [0, 1] },
  ], { schema });

  const tableSchema = await table.schema();
  const vecMeta = tableSchema.fields.find((f) => f.name === "vector")?.metadata.get(arterydb.EMBEDDING_METADATA_KEY);
  assert.ok(vecMeta);
  assert.deepEqual(JSON.parse(vecMeta), { name: "keyword-test", sourceColumn: "text", vectorColumn: "vector", options: { dim: 2 } });

  assert.deepEqual(seen.pop(), ["sleepy cat", "happy dog"]);
  const row3 = (await table.query().where("id = 3").toArray())[0]!;
  assert.deepEqual([...row3.vector], [0, 1]);

  await table.add([{ id: 4, text: "playful cat" }]);
  assert.deepEqual(seen.pop(), ["playful cat"]);
  await table.close();

  const reopened = await db.openTable("pets");
  await reopened.add([{ id: 5, text: "loud dog" }]);
  assert.deepEqual(seen.pop(), ["loud dog"]);

  const vecHits = await reopened.search("cat", "vector").limit(2).toArray();
  assert.deepEqual(vecHits.map((r) => r.id).sort(), [1, 4]);
  assert.deepEqual(seen.pop(), ["cat"]);

  const autoHits = await reopened.search("cat", "auto").limit(2).toArray();
  assert.deepEqual(autoHits.map((r) => r.id).sort(), [1, 4]);
  assert.deepEqual(seen.pop(), ["cat"]);

  const hybridHits = await reopened.search("playful cat", "hybrid").limit(2).toArray();
  assert.equal(hybridHits[0]!.id, 4);
  assert.deepEqual(seen.pop(), ["playful cat"]);

  const ftsHits = await reopened.search("sleepy", "fts").toArray();
  assert.deepEqual(ftsHits.map((r) => r.id), [1]);

  const empty = await db.createEmptyTable("empty_pets", schema);
  await empty.add([{ id: 10, text: "tiny cat" }]);
  assert.deepEqual((await empty.search("cat", "vector").limit(1).toArray()).map((r) => r.id), [10]);

  class SimpleEmbed extends arterydb.EmbeddingFunction<string> {
    ndims(): number { return 2; }
    override async embed(batch: string[]): Promise<number[][]> {
      return batch.map((s) => (s.includes("x") ? [1, 0] : [0, 1]));
    }
  }
  registry.register("simple-test")(SimpleEmbed);
  const simple = registry.get("simple-test")!.create();
  const sSchema = arterydb.LanceSchema({ id: new Int32(), body: simple.sourceField(new Utf8()), vec: simple.vectorField() });
  const st = await db.createTable("simple", [{ id: 1, body: "x" }, { id: 2, body: "y" }], { schema: sSchema });
  assert.deepEqual((await st.search("x", "vector").limit(1).toArray()).map((r) => r.id), [1]);

  const plain = await db.createTable("plain", [{ id: 1, text: "alpha" }], {
    schema: new Schema([new Field("id", new Int32(), false), new Field("text", new Utf8(), true)]),
  });
  assert.deepEqual((await plain.search("alpha", "auto").toArray()).map((r) => r.id), [1]);
  await assert.rejects(async () => plain.search("alpha", "vector").toArray(), { kind: "Unsupported" });
  await assert.rejects(async () => plain.search("alpha", "hybrid").toArray(), { kind: "Unsupported" });

  registry.reset();
  await assert.rejects(reopened.add([{ id: 6, text: "cat" }]), { kind: "NotFound" });
  await assert.rejects(reopened.search("cat", "vector").toArray(), { kind: "NotFound" });
});

test("branches fork copy-on-write, diff and cherry-pick", async () => {
  const db = await arterydb.connect(join(root, "branches"));
  const table = await db.createTable("t", [1, 2, 3].map((id) => ({ id, text: `row ${id}`, vector: [id, 1] })));
  assert.equal(table.currentBranch(), null);
  const branches = await table.branches();
  assert.deepEqual(await branches.list(), {});

  const dev = await branches.create("dev");
  assert.equal(dev.currentBranch(), "dev");
  await assert.rejects(dev.add([{ id: 4, text: "row 4", vector: [4, 1] }], { mode: "overwrite" }), {
    kind: "Invalid",
    message: "overwrite is not supported on a branch",
  });
  await dev.add([{ id: 4, text: "row 4", vector: [4, 1] }]);
  await dev.delete("id = 2");
  await dev.optimize();
  const ids = async (t: typeof table) => (await t.query().select(["id"]).toArray()).map((row) => row.id as number).sort((a, b) => a - b);
  assert.deepEqual(await ids(dev), [1, 3, 4]);
  assert.deepEqual(await ids(table), [1, 2, 3]);
  assert.equal(dev.currentBranch(), "dev");

  const listed = await branches.list();
  assert.deepEqual(Object.keys(listed), ["dev"]);
  assert.equal(listed.dev!.parentVersion, 1);
  assert.equal(listed.dev!.parentBranch, undefined);
  assert.ok(listed.dev!.manifestSize > 0);

  const diff = await branches.diff("dev");
  assert.deepEqual(
    [diff.branch, diff.parentBranch, diff.baseVersion, diff.mainVersion, diff.schemaChanged, diff.rowsAdded, diff.rowsDeleted, diff.conflict],
    ["dev", null, 1, 1, false, 1, 1, false],
  );
  const preview = await branches.cherryPick("dev", true);
  assert.equal(preview.status, "dry_run");
  assert.deepEqual(await ids(table), [1, 2, 3]);
  const applied = await branches.cherryPick("dev");
  assert.equal(applied.status, "applied");
  assert.equal(applied.rowsAdded, 1);
  assert.equal(applied.rowsDeleted, 1);
  assert.deepEqual(await ids(table), [1, 3, 4]);

  const pinned = await branches.checkout("dev", 1);
  assert.equal(pinned.currentBranch(), "dev");
  assert.equal(await pinned.version(), 1);
  await assert.rejects(pinned.add([{ id: 9, text: "x", vector: [9, 1] }]), /cannot be modified when a specific version is checked out/);
  assert.deepEqual(await ids(pinned), [1, 2, 3]);

  const main = await branches.checkout("main");
  assert.equal(main.currentBranch(), null);
  assert.deepEqual(await ids(main), [1, 3, 4]);

  const child = await branches.create("child", "dev");
  assert.equal(child.currentBranch(), "child");
  await assert.rejects(branches.delete("dev"), { kind: "Invalid" });
  await branches.delete("child");
  await branches.delete("dev");
  assert.deepEqual(await branches.list(), {});
  await assert.rejects(branches.checkout("dev"), { kind: "NotFound" });

  const changed = await branches.create("schema");
  await changed.addColumns([{ name: "twice", valueSql: "id * 2" }]);
  const conflicted = await branches.diff("schema");
  assert.equal(conflicted.schemaChanged, true);
  assert.equal(conflicted.conflict, true);
  const failed = await branches.cherryPick("schema");
  assert.equal(failed.status, "failed");
  assert.ok(failed.reason);

  const table2 = await db.createTable("tags", [{ id: 1, vector: [1, 0] }]);
  await table2.add([{ id: 2, vector: [0, 1] }]);
  const tags = await table2.tags();
  await tags.create("first", 1);
  const b2 = await table2.branches();
  const fromTag = await b2.create("fromTag", { fromTag: "first" });
  assert.deepEqual(await ids(fromTag), [1]);
  const fromVersion = await b2.create("fromVersion", "main", 1);
  assert.deepEqual(await ids(fromVersion), [1]);
  await assert.rejects(b2.create("bad", { fromTag: "first", fromRef: "main" } as never), { kind: "Invalid" });
  await assert.rejects(b2.create("main"), { kind: "Invalid" });
});

test("rejects single-letter URI schemes as unsupported", async () => {
  await assert.rejects(arterydb.connect("a://bucket/path"), { kind: "Unsupported" });
});

test("connectWith disconnects the database handle when setup fails", async () => {
  let disconnected: bigint[] = [];
  const driver = {
    resolve: (uri: string) => uri,
    connect: async () => 42n,
    setVerifyOnOpen: async () => {
      throw new Error("verify failed");
    },
    disconnect: async (db: bigint) => {
      disconnected.push(db);
    },
  } as never;
  await assert.rejects(connectWith(driver, "db", undefined, undefined, { verifyOnOpen: true }), /verify failed/);
  assert.deepEqual(disconnected, [42n]);
  disconnected = [];
  await assert.rejects(connectWith(driver, "db", async () => {
    throw new Error("setup failed");
  }), /setup failed/);
  assert.deepEqual(disconnected, [42n]);
  const failing = {
    resolve: (uri: string) => uri,
    connect: async () => 7n,
    disconnect: async () => {
      throw new Error("disconnect failed");
    },
  } as never;
  await assert.rejects(connectWith(failing, "db", async () => {
    throw new Error("setup failed");
  }), /setup failed/);
});

test("verifyOnOpen catches a damaged segment while default open skips sections", async () => {
  const dir = join(root, "verify-on-open");
  const table = await (await arterydb.connect(dir)).createTable("t", [{ id: 1, text: "unmistakable", vector: [1, 0] }]);
  await table.optimize();
  await table.close();
  const folder = join(dir, "t.artery");
  const [name] = readdirSync(folder).filter((entry) => entry.startsWith("seg-") && entry.endsWith(".art"));
  const path = join(folder, name!);
  const data = readFileSync(path);
  const at = data.indexOf(Buffer.from("unmistakable"));
  assert.ok(at >= 0);
  data[at] = data[at]! ^ 0x10;
  writeFileSync(path, data);

  const lazy = await (await arterydb.connect(dir)).openTable("t");
  await assert.rejects(lazy.verify(), { kind: "Corrupt" });
  await lazy.close();

  const strict = await arterydb.connect(dir, { verifyOnOpen: true });
  await assert.rejects(strict.openTable("t"), { kind: "Corrupt" });
});
