import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";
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

test("another process finds what this one wrote", async () => {
  const db = await arterydb.connect({ uri: pathToFileURL(join(root, "handover")).href });
  const table = await db.createTable("docs", [{ id: 1, vector: [1, 0] }]);
  const script = `
    import { connect } from ${JSON.stringify(new URL("../dist/index.js", import.meta.url).href)};
    const table = await (await connect(process.argv[1])).openTable("docs");
    await table.add([{ id: 2, vector: [0, 1] }]);
    console.log(await table.countRows());`;
  const run = () => execFileSync(process.execPath, ["--input-type=module", "-e", script, join(root, "handover")], { stdio: "pipe" });
  assert.throws(run, /Locked/);
  await table.close();
  assert.equal(run().toString().trim(), "2");
  assert.equal(await (await db.openTable("docs")).countRows(), 2);
});

test("only opens directories on this machine", async () => {
  await assert.rejects(arterydb.connect("s3://bucket/db"), { kind: "Unsupported" });
});
