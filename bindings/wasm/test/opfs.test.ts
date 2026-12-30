import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { FileSystem } from "../build-test/wasm/src/files.js";
import { BrowserStorage } from "../build-test/wasm/src/opfs.js";

class PowerCut extends Error {}

class Disk {
  durable = new Uint8Array(0);
  current = new Uint8Array(0);
  open = false;
}

const disks = new Map<string, Disk>();
let left = Infinity;
let torn = 0;

function spend(): void {
  if (left-- <= 0) throw new PowerCut();
}

function handle(disk: Disk) {
  const put = (to: Uint8Array, from: Uint8Array, at: number) => {
    const out = new Uint8Array(Math.max(to.length, at + from.length));
    out.set(to);
    out.set(from, at);
    return out;
  };
  return {
    read(into: Uint8Array, { at }: { at: number }) {
      const part = disk.current.subarray(at, at + into.length);
      into.set(part);
      return part.length;
    },
    write(bytes: Uint8Array, { at }: { at: number }) {
      if (left <= 0) disk.durable = put(disk.durable, bytes.subarray(0, Math.floor(bytes.length * torn)), at);
      spend();
      disk.current = put(disk.current, bytes, at);
      return bytes.length;
    },
    truncate(size: number) {
      const out = new Uint8Array(size);
      out.set(disk.current.subarray(0, size));
      disk.current = out;
    },
    getSize: () => disk.current.length,
    flush() {
      spend();
      disk.durable = disk.current;
    },
    close() {
      disk.open = false;
    },
  };
}

function restart(): void {
  left = Infinity;
  for (const disk of disks.values()) {
    disk.current = disk.durable;
    disk.open = false;
  }
}

class FakeFileHandle {
  private readonly name: string;
  constructor(name: string) {
    this.name = name;
  }
  async createSyncAccessHandle() {
    const disk = disks.get(this.name)!;
    if (disk.open) throw Object.assign(new Error("in use"), { name: "NoModificationAllowedError" });
    disk.open = true;
    return handle(disk);
  }
}

const dir = {
  async *keys() {
    yield* disks.keys();
  },
  async getFileHandle(name: string) {
    if (!disks.has(name)) disks.set(name, new Disk());
    return new FakeFileHandle(name);
  },
  async getDirectoryHandle() {
    return dir;
  },
};
Object.assign(globalThis, { FileSystemFileHandle: FakeFileHandle });
Object.defineProperty(globalThis, "navigator", { value: { storage: { getDirectory: async () => dir } }, configurable: true });

beforeEach(() => {
  disks.clear();
  left = Infinity;
});

const CREATE = 1 | 2 | 4;

function save(fs: FileSystem, path: string, text: string): void {
  const fd = fs.openFile(path, CREATE | 16);
  fs.write(fd, 0, new TextEncoder().encode(text));
  fs.sync(fd);
  fs.close(fd);
}

function load(storage: BrowserStorage): Record<string, string> {
  return Object.fromEntries(
    [...storage.files].map(([path, file]) => {
      const bytes = new Uint8Array(file.size());
      file.read(0, bytes);
      return [path, new TextDecoder().decode(bytes)];
    }),
  );
}

test("ignores unrelated files and never truncates files without a pool header", async () => {
  const unrelated = Uint8Array.of(1, 2, 3, 4, 5);
  const extra = new Disk();
  extra.current = unrelated.slice();
  extra.durable = unrelated.slice();
  disks.set("notes.txt", extra);
  const numeric = new Disk();
  numeric.current = unrelated.slice();
  numeric.durable = unrelated.slice();
  disks.set("0", numeric);
  const storage = await BrowserStorage.open();
  assert.deepEqual(disks.get("notes.txt")!.current, unrelated);
  assert.deepEqual(disks.get("0")!.current, unrelated);
  const fs = new FileSystem(storage);
  fs.mkdir("/db");
  save(fs, "/db/a", "one");
  assert.deepEqual(load(storage), { "/db/a": "one" });
  assert.ok(disks.size > 2);
  storage.close();
  assert.deepEqual(disks.get("notes.txt")!.current, unrelated);
  assert.deepEqual(disks.get("0")!.current, unrelated);
});

test("refuses bad storage names", async () => {
  for (const name of ["", ".", "..", "a/b", "a\\b", "parent/child", "x..y"]) {
    await assert.rejects(BrowserStorage.open(name), { kind: "Invalid" }, name);
  }
});

test("files are there after a restart, and freed ones are reused empty", async () => {
  const storage = await BrowserStorage.open();
  const fs = new FileSystem(storage);
  fs.mkdir("/db");
  save(fs, "/db/a", "one");
  save(fs, "/db/b", "two");
  fs.rename("/db/b", "/db/a");
  save(fs, "/db/c", "three");
  fs.remove("/db/c");
  const count = disks.size;
  restart();

  const again = await BrowserStorage.open();
  assert.deepEqual(load(again), { "/db/a": "two" });
  assert.deepEqual(new FileSystem(again).list("/db"), ["fa"]);
  for (let i = 0; i < 100; i++) {
    await again.prepare();
    again.create("/x");
    assert.equal(again.files.get("/x")!.size(), 0);
    const blob = again.files.get("/x")!;
    blob.write(0, new Uint8Array(10));
    again.remove("/x");
    again.recycle(blob);
  }
  assert.ok(disks.size <= count + 1, "the pool does not grow when files are replaced");
});

test("only one page at a time, until it closes", async () => {
  const storage = await BrowserStorage.open();
  await assert.rejects(BrowserStorage.open(), { kind: "Locked" });
  storage.close();
  (await BrowserStorage.open()).close();
});

test("a power cut at any write leaves the old state or the new one", async () => {
  const steps: [run: (fs: FileSystem) => void, after: Record<string, string>][] = [
    [(fs) => save(fs, "/tmp", "new"), { "/a": "old", "/b": "keep", "/tmp": "new" }],
    [(fs) => fs.rename("/tmp", "/a"), { "/a": "new", "/b": "keep" }],
    [(fs) => save(fs, "/tmp", "newer"), { "/a": "new", "/b": "keep", "/tmp": "newer" }],
    [(fs) => fs.rename("/tmp", "/a"), { "/a": "newer", "/b": "keep" }],
    [(fs) => fs.remove("/a"), { "/b": "keep" }],
  ];
  let cuts = 0;
  for (torn of [0, 0.1, 0.5, 0.9, 1]) {
    for (let budget = 0; ; budget++) {
      disks.clear();
      left = Infinity;
      const fs = new FileSystem(await BrowserStorage.open());
      save(fs, "/a", "old");
      save(fs, "/b", "keep");

      left = budget;
      let done = 0;
      try {
        for (const [run] of steps) {
          run(fs);
          done++;
        }
      } catch (error) {
        assert.ok(error instanceof PowerCut);
      }
      const finished = left >= 0;
      restart();
      const found = load(await BrowserStorage.open());
      if (finished) {
        assert.deepEqual(found, steps.at(-1)![1]);
        break;
      }
      cuts++;
      const before = done === 0 ? { "/a": "old", "/b": "keep" } : steps[done - 1]![1];
      const seen = JSON.stringify(blank(found));
      const allowed = [before, steps[done]![1]].map((state) => JSON.stringify(blank(state)));
      assert.ok(allowed.includes(seen), `cut ${budget} of step ${done}, torn ${torn}: ${seen}`);

      restart();
      assert.deepEqual(load(await BrowserStorage.open()), found);
    }
  }
  assert.ok(cuts > 50, `only ${cuts} cuts`);

  function blank(state: Record<string, string>): [string, string][] {
    return Object.entries(state).map(([path, text]): [string, string] => [path, path === "/tmp" ? "" : text]).sort();
  }
});
