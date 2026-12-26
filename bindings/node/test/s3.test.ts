import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createConnection, createServer } from "node:net";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";
import * as arterydb from "arterydb";

const s0 = join(homedir(), ".local", "bin", "s0");
const root = mkdtempSync(join(tmpdir(), "arterydb-s3-"));
const data = join(root, "data");
mkdirSync(data, { recursive: true });
after(() => {
  try {
    rmSync(root, { recursive: true, force: true });
  } catch {
    // Windows may keep files of a table that is still open.
  }
});

async function freePort(): Promise<number> {
  return await new Promise((resolve, reject) => {
    const server = createServer();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close(() => resolve(port));
    });
  });
}

async function waitPort(port: number): Promise<void> {
  for (let i = 0; i < 200; i++) {
    const ok = await new Promise<boolean>((resolve) => {
      const socket = createConnection({ host: "127.0.0.1", port });
      socket.once("connect", () => { socket.destroy(); resolve(true); });
      socket.once("error", () => resolve(false));
    });
    if (ok) return;
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error("s0 did not listen");
}


const hasS0 = existsSync(s0);

test("S3 and file:// URIs work through the Node driver", { skip: !hasS0 && "s0 server not installed" }, async () => {
  const port = await freePort();
  const env = { ...process.env, MINIO_ROOT_USER: "artery", MINIO_ROOT_PASSWORD: "artery-secret" };
  const proc = spawn(s0, ["server", "--data", data, "--listen", `127.0.0.1:${port}`], {
    env,
    stdio: "ignore",
  });
  try {
    await waitPort(port);
    const endpoint = `http://127.0.0.1:${port}`;
    const python = existsSync("/tmp/artery-venv/bin/python") ? "/tmp/artery-venv/bin/python" : "python3";
    execFileSync(python, [
      "-c",
      "import boto3,sys\ns3=boto3.client('s3',endpoint_url=sys.argv[1],aws_access_key_id='artery',aws_secret_access_key='artery-secret',region_name='us-east-1')\n" +
        "try: s3.create_bucket(Bucket=sys.argv[2])\n" +
        "except Exception: pass\n",
      endpoint,
      "artery-node-test",
    ]);
    const storageOptions: Record<string, string> = {
      aws_access_key_id: "artery",
      aws_secret_access_key: "artery-secret",
      aws_region: "us-east-1",
      aws_endpoint: endpoint,
      allow_http: "true",
      virtual_hosted_style_request: "false",
      cache_dir: join(root, "cache"),
    };
    const uri = `s3://artery-node-test/db-${Date.now()}`;
    const db = await arterydb.connect(uri, { storageOptions });
    const table = await db.createTable("docs", [
      { id: 1, text: "hello world", vector: [1, 2] },
      { id: 2, text: "other words", vector: [3, 4] },
    ]);
    await table.add([{ id: 3, text: "third row", vector: [5, 6] }]);
    const nearest = await table.search([5, 6]).limit(1).toArray();
    assert.equal(nearest[0]!.id, 3);
    await table.optimize();
    await table.close();

    const reopened = await (await arterydb.connect(uri, { storageOptions })).openTable("docs");
    assert.equal(await reopened.countRows(), 3);
    const text = await reopened.search("hello", "fts").toArray();
    assert.deepEqual(text.map((row) => row.id), [1]);
    await reopened.close();

    const local = join(root, "with space");
    mkdirSync(local);
    const fileUri = pathToFileURL(local).href;
    const localTable = await (await arterydb.connect(fileUri)).createTable("t", [{ id: 7, vector: [1, 1] }]);
    assert.equal(await localTable.countRows(), 1);
    await localTable.close();
  } finally {
    proc.kill();
  }
});
