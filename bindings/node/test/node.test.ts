import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";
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

test("only opens directories on this machine", async () => {
  await assert.rejects(arterydb.connect("s3://bucket/db"), { kind: "Unsupported" });
});
