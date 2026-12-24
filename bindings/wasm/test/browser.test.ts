/** Runs the built package in Chromium: from the page, and from a worker that keeps its files. */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, test } from "node:test";
import { type Browser, type BrowserContext, chromium, type Page } from "playwright-core";

const browserPath = [
  process.env.ARTERYDB_CHROMIUM, "/opt/pw-browsers/chromium", "/usr/bin/chromium", "/usr/bin/google-chrome",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find((path) => path && existsSync(path));
const skip = browserPath ? false : "no Chromium found; set ARTERYDB_CHROMIUM";

/** Runs the body of a message in a worker, with the package as `arterydb`, and posts back the result. */
const WORKER = `
import * as arterydb from "/dist/index.js";
let storage;
globalThis.open = async (name) => arterydb.connect("db", { storage: (storage ??= await arterydb.BrowserStorage.open(name)) });
globalThis.shut = () => { storage.close(); storage = undefined; };
onmessage = async ({ data }) => {
  try {
    const run = new (async () => {}).constructor("arterydb", data);
    postMessage({ value: await run(arterydb) });
  } catch (error) {
    postMessage({ error: String(error.kind ?? error.stack) });
  }
};`;

const TYPES: Record<string, string> = { js: "text/javascript", wasm: "application/wasm", map: "application/json" };
const server = createServer(async (request, response) => {
  const url = request.url!;
  if (url === "/worker.js") return void response.setHeader("content-type", TYPES.js!).end(WORKER);
  if (!url.startsWith("/dist/")) return void response.setHeader("content-type", "text/html").end("<!doctype html>");
  try {
    const body = await readFile(new URL(`..${url}`, import.meta.url));
    response.setHeader("content-type", TYPES[url.split(".").pop()!] ?? "text/plain").end(body);
  } catch {
    response.writeHead(404).end();
  }
});

let browser: Browser;
let context: BrowserContext;
let address: string;

before(async () => {
  if (skip) return;
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
  address = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
  browser = await chromium.launch({ executablePath: browserPath });
  context = await browser.newContext();
});
after(async () => {
  await browser?.close();
  server.close();
});

async function visit(): Promise<Page> {
  const page = await context.newPage();
  await page.goto(address);
  await page.evaluate(() => {
    const worker = new Worker("/worker.js", { type: "module" });
    worker.onerror = (event) => console.error(event.message);
    (globalThis as any).ask = (body: string) =>
      new Promise((resolve) => {
        worker.onmessage = ({ data }) => resolve(data);
        worker.postMessage(body);
      });
  });
  return page;
}

const ask = (page: Page, body: string) => page.evaluate((text) => (globalThis as any).ask(text), body);

test("searches in the page, in memory", { skip }, async () => {
  const page = await visit();
  const found = await page.evaluate(async () => {
    const arterydb = await import("/dist/index.js" as string);
    const db = await arterydb.connect("db");
    const table = await db.createTable("docs", [{ id: 1, vector: [1, 0] }, { id: 2, vector: [0, 1] }]);
    const refused = await arterydb.BrowserStorage.open().catch((error: { kind: string }) => error.kind);
    return { refused, ids: (await table.search([0, 1]).toArray()).map((row: { id: number }) => row.id) };
  });
  assert.deepEqual(found, { refused: "Unsupported", ids: [2, 1] });
  await page.close();
});

test("fetches the engine's other files when a call needs it, and says so if it cannot", { skip }, async () => {
  const page = await visit();
  await page.route("**/arterydb-extras.wasm", (route) => route.abort());
  const run = () => page.evaluate(async () => {
    const arterydb = await import("/dist/index.js" as string);
    const db = await arterydb.connect("db");
    const table = await db.createTable("docs", [{ id: 1, vector: [1, 0] }], { mode: "overwrite" }).catch((error: Error) => error);
    if (table instanceof Error) return table.message;
    await table.optimize();
    return table.countRows();
  });
  assert.match(String(await run()), /arterydb-extras\.wasm, which could not be loaded/);
  await page.unroute("**/arterydb-extras.wasm");
  assert.equal(await run(), 1);
  await page.close();
});

test("once every file is loaded, a page works offline", { skip }, async () => {
  const page = await visit();
  const fetched = () => page.evaluate(() => performance.getEntriesByType("resource").map((entry) => entry.name.split("/").pop()));
  await page.evaluate(async () => {
    const db = await (await import("/dist/index.js" as string)).connect("db");
    await (await db.createTable("docs", [{ id: 1, vector: [1, 0] }])).search([1, 0]).toArray();
  });
  const wasm = async () => (await fetched()).filter((name) => name?.endsWith(".wasm")).sort();
  assert.deepEqual(await wasm(), ["arterydb.wasm"]);
  await page.evaluate(async () => (await import("/dist/index.js" as string)).preload());
  assert.deepEqual(await wasm(), ["arterydb-extras.wasm", "arterydb-regex.wasm", "arterydb-text.wasm", "arterydb.wasm"]);
  await context.setOffline(true);
  try {
    assert.equal(await page.evaluate(async () => {
      const table = await (await (await import("/dist/index.js" as string)).connect("db")).openTable("docs");
      await table.optimize();
      return table.countRows();
    }), 1);
  } finally {
    await context.setOffline(false);
  }
  await page.close();
});

test("a worker's database survives closing the page, and only one worker has it", { skip }, async () => {
  const page = await visit();
  const made = await ask(page, `
    const table = await (await open()).createTable("docs", Array.from({ length: 500 }, (_, id) => ({ id, text: "word" + id, vector: [id, 0] })));
    await table.optimize();
    await table.add([{ id: 500, text: "last", vector: [500, 0] }]);
    return table.countRows();`);
  assert.deepEqual(made, { value: 501 });

  const second = await visit();
  assert.deepEqual(await ask(second, `return (await open()).tableNames();`), { error: "Locked" });
  await page.close(); // Without closing the table, as pages do.

  const read = `
    const table = await (await open()).openTable("docs");
    const near = await table.search([499.6, 0]).limit(2).toArray();
    const text = await table.search("word42", "fts").toArray();
    return [await table.countRows(), near.map((row) => row.id), text.map((row) => row.id)];`;
  // The browser lets go of a closed page's files a moment later.
  let found = await ask(second, read);
  for (let i = 0; i < 20 && found.error === "Locked"; i++) {
    await new Promise((wait) => setTimeout(wait, 100));
    found = await ask(second, read);
  }
  assert.deepEqual(found, { value: [501, [500, 499], [42]] });
  await second.close();
});
