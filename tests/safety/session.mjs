// What session.py does, through the Node package.
import { openSync, writeSync } from "node:fs";
import { connect, Index } from "../../bindings/node/dist/index.js";

const DIM = 8;
const row = (i) => ({
  id: i,
  tag: i % 7 === 0 ? null : ["red", "green", "blue"][i % 3],
  text: `word${i} common w${i % 50}`,
  score: i / 4,
  even: i % 2 === 0,
  vector: Array.from({ length: DIM }, (_, j) => ((i * (i * (31 + j * j) + 7919 + 104729 * j)) % 10007) / 10007 - 0.5),
});
const rows = (first, end) => Array.from({ length: end - first }, (_, k) => row(first + k));

const [root, steps] = process.argv.slice(2);
const notes = openSync(`${root}/notes`, "a");
const note = (text) => writeSync(notes, `${text}\n`);

const versionWith = async (table, count) => {
  const old = await db.openTable("t");
  try {
    for (const { version } of (await table.listVersions()).reverse()) {
      await old.checkout(version);
      if ((await old.countRows()) === count) return version;
    }
    return 0;
  } finally {
    await old.close();
  }
};

let db, table, branch;
for (const [at, [what, ...args]] of JSON.parse(steps).entries()) {
  note(`begin ${at}`);
  try {
    if (what === "heal") writeSync(notes, "heal\n");
    db ??= await connect(root);
    if (what === "create") table = await db.createTable("t", rows(...args));
    else if (what === "overwrite") table = await db.createTable("t", rows(...args), { mode: "overwrite" });
    else if (what === "drop") {
      table = undefined;
      await db.dropTable("t");
    } else if (what === "reopen" || what === "heal") {
      const oldBranch = branch;
      branch = undefined;
      await oldBranch?.close();
      const old = table;
      table = undefined;
      await old?.close();
      table = await db.openTable("t");
    } else if (what === "branch_create") branch = await (await table.branches()).create(args[0]);
    else if (what === "branch_add") await branch.add(rows(...args));
    else if (what === "branch_optimize") await branch.optimize();
    else if (what === "branch_delete") {
      const old = branch;
      branch = undefined;
      await old?.close();
      await (await table.branches()).delete(args[0]);
    } else if (what === "add") await table.add(rows(...args));
    else if (what === "delete") await table.delete(`id >= ${args[0]} and id < ${args[1]}`);
    else if (what === "merge" || what === "replace") {
      const merge = table.mergeInsert("id").whenMatchedUpdateAll().whenNotMatchedInsertAll();
      if (what === "replace") merge.whenNotMatchedBySourceDelete();
      await merge.execute(rows(...args));
    } else if (what === "optimize") await table.optimize();
    else if (what === "restore") await table.restore(await versionWith(table, args[1] - args[0]));
    else if (what === "clean") await table.optimize({ cleanupOlderThan: new Date(Date.now() + 1000) });
    else if (what === "index") {
      const { metric, encoding } = args[0];
      await table.createIndex("vector", { config: Index.graph({ distanceType: metric, encoding }) });
    }
    note(`done ${at}`);
  } catch (e) {
    // A drop that fails may have got as far as removing the table.
    const word = e.kind === "Poisoned" || what === "drop" ? "unknown" : "failed";
    note(`${word} ${at} ${e.kind ?? e.name}: ${e.message}`);
  }
  if (table) {
    try {
      note(`rows ${await table.countRows()}`);
    } catch (e) {
      note(`uncounted ${e.kind ?? e.name}: ${e.message}`);
    }
  }
}
