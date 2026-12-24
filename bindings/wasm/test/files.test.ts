import assert from "node:assert/strict";
import { test } from "node:test";
import * as files from "../build-test/wasm/src/files.js";
import { MemoryStorage } from "../build-test/wasm/src/memory.js";

const CREATE = 1 | 2 | 4;
const fails = (code: number, run: () => unknown) =>
  assert.throws(run, (error: unknown) => error instanceof files.FileError && error.code === code);
const bytes = (text: string) => new TextEncoder().encode(text);
const text = (from: Uint8Array) => new TextDecoder().decode(from);

test("reads, writes, appends and truncates through descriptors", () => {
  const fs = new files.FileSystem(new MemoryStorage());
  const fd = fs.openFile("/a", CREATE);
  fs.write(fd, -1, bytes("hello"));
  fs.write(fd, -1, bytes(" world"));
  fs.write(fd, 0, bytes("J"));
  const into = new Uint8Array(20);
  assert.equal(fs.read(fd, 0, into), 11);
  assert.equal(text(into.subarray(0, 11)), "Jello world");
  assert.equal(fs.read(fd, 11, into), 0);
  assert.equal(fs.read(fd, 100, into), 0);

  fs.truncate(fd, 2);
  fs.write(fd, 4, bytes("!"));
  assert.equal(fs.read(fd, 0, into), 5);
  assert.deepEqual([...into.subarray(0, 5)], [74, 101, 0, 0, 33]);

  const log = fs.openFile("/a", 2 | 32);
  fs.write(log, -1, bytes("?"));
  assert.equal(fs.size(fd), 6);
  fails(files.INVALID, () => fs.write(log, 0, bytes("x")));
  fails(files.BAD_FD, () => fs.read(log, 0, into));
  fs.close(fd);
  fails(files.BAD_FD, () => fs.size(fd));
});

test("keeps directories, and refuses what a file system refuses", () => {
  const fs = new files.FileSystem(new MemoryStorage());
  fails(files.NOT_FOUND, () => fs.openFile("/db/a", CREATE));
  fs.mkdir("/db");
  fails(files.EXISTS, () => fs.mkdir("/db"));
  fs.close(fs.openFile("/db/a", CREATE));
  fails(files.EXISTS, () => fs.openFile("/db/a", CREATE | 8));
  fails(files.NOT_FOUND, () => fs.openFile("/db/b", 1));
  fails(files.IS_DIR, () => fs.openFile("/db", 1));
  fails(files.NOT_DIR, () => fs.openFile("/db/a/b", CREATE));
  fs.mkdir("/db/sub");
  assert.deepEqual(fs.list("/db").sort(), ["dsub", "fa"]);
  assert.deepEqual(fs.list("/"), ["ddb"]);
  fails(files.NOT_EMPTY, () => fs.remove("/db"));
  assert.equal(fs.kind("/db"), 1);
  assert.equal(fs.kind("/db/a"), 0);
  fs.remove("/db/sub");
  fs.remove("/db/a");
  fs.remove("/db");
  assert.deepEqual(fs.list("/"), []);
});

test("an open file outlives its name", () => {
  const fs = new files.FileSystem(new MemoryStorage());
  const old = fs.openFile("/a", CREATE);
  fs.write(old, -1, bytes("old"));
  const next = fs.openFile("/b", CREATE);
  fs.write(next, -1, bytes("new"));
  fs.rename("/b", "/a");
  const into = new Uint8Array(3);
  fs.read(old, 0, into);
  assert.equal(text(into), "old");
  fs.read(fs.openFile("/a", 1), 0, into);
  assert.equal(text(into), "new");
  fails(files.NOT_FOUND, () => fs.kind("/b"));
});

test("locks exclude other descriptors until released", () => {
  const fs = new files.FileSystem(new MemoryStorage());
  const [a, b] = [fs.openFile("/a", CREATE), fs.openFile("/a", CREATE)];
  fs.lock(a, 2);
  fails(files.WOULD_BLOCK, () => fs.lock(b, 1));
  fs.lock(a, 0);
  fs.lock(a, 1);
  fs.lock(b, 1);
  fails(files.WOULD_BLOCK, () => fs.lock(b, 2));
  fs.close(a);
  fs.lock(b, 2);
});

test("normalizes paths", () => {
  assert.equal(files.normal("./a//b/../c/"), "/a/c");
  assert.equal(files.normal("../.."), "/");
});
