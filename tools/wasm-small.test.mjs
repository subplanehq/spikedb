// Checks wasm-small.c against JavaScript's own functions and published XXH64 results.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const folder = mkdtempSync(join(tmpdir(), "wasm-small-"));
const names = ["differ", "equal", "order", "push_number", "malformed", "past_ascii", "hash_new", "hash_add", "hash_end", "hash"];
const module = join(folder, "small.wasm");
try {
  execFileSync(process.env.WASM_CC ?? "clang", [
    "--target=wasm32-unknown-unknown", "-nostdlib", "-msimd128", "-mbulk-memory", "-Oz",
    fileURLToPath(new URL("wasm-small.c", import.meta.url)), "-o", module,
    "-Wl,--no-entry", "-Wl,--allow-undefined", "-Wl,--export-memory", "-Wl,--initial-memory=1048576",
    ...names.map((name) => `-Wl,--export=wasm_${name}`),
  ]);
  var { instance } = await WebAssembly.instantiate(readFileSync(module), { env: { wasm_push: (_text, at, length) => pushed(at, length) } });
} finally {
  rmSync(folder, { recursive: true });
}
const small = Object.fromEntries(names.map((name) => [name, instance.exports[`wasm_${name}`]]));
const memory = Buffer.from(instance.exports.memory.buffer);
let last = "";
const pushed = (at, length) => { last = memory.toString("latin1", at, at + Number(length)); };

const [A, B] = [200_000, 300_000];
const put = (at, bytes) => { memory.set(bytes, at); return at; };
/** A Blood `str` at `at`, with its bytes in it if they fit and `inside`. */
const text = (at, bytes, inside) => {
  if (inside && bytes.length <= 23) {
    memory.fill(0, at, at + 24);
    put(at, bytes);
    memory[at + 23] = 0x80 | bytes.length;
  } else {
    memory.writeUInt32LE(put(at + 64, bytes), at);
    memory.writeBigUInt64LE(BigInt(bytes.length), at + 8);
    memory.writeBigInt64LE(0n, at + 16);
  }
  return at;
};

let seed = 1;
const random = (below) => (seed = (seed * 48_271) % 2_147_483_647) % below;

test("bytes compare as they do elsewhere, at every length and offset", () => {
  for (let i = 0; i < 20_000; i++) {
    const a = Buffer.from(Array.from({ length: random(70) }, () => random(3) * 127));
    let b = Buffer.from(a.subarray(0, a.length - random(3)));
    if (b.length > 0 && random(2)) b[random(b.length)] = random(256);
    if (random(4) === 0) b = Buffer.concat([b, Buffer.from([random(256)])]);
    const n = Math.min(a.length, b.length);
    let same = 0;
    while (same < n && a[same] === b[same]) same++;
    assert.equal(small.differ(put(A + 1, a), put(B, b), n), same);
    const [x, y] = [text(A, a, random(2)), text(B, b, random(2))];
    assert.equal(small.equal(x, y), Number(a.equals(b)));
    assert.equal(small.order(x, y), Buffer.compare(a, b) + 1);
  }
});

test("numbers are written in decimal", () => {
  for (const n of [0n, 7n, 10n, 99n, 100n, 4294967296n, 9223372036854775808n, 18446744073709551615n]) {
    small.push_number(A, n, 0);
    assert.equal(last, String(n));
    small.push_number(A, n, 1);
    assert.equal(last, `-${n}`);
  }
});

test("the first byte that is not ASCII is found from any place on", () => {
  for (let i = 0; i < 20_000; i++) {
    const bytes = Buffer.from(Array.from({ length: random(60) }, () => (random(30) ? random(128) : 128 + random(128))));
    const [from, to] = [random(bytes.length + 1), random(bytes.length + 1)].sort((a, b) => a - b);
    const found = bytes.subarray(from, to).findIndex((b) => b > 127);
    assert.equal(small.past_ascii(put(A + 1, bytes), from, to), found < 0 ? to : from + found);
  }
});

test("malformed UTF-8 is found where a strict decoder finds it", () => {
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  const valid = (bytes) => { try { decoder.decode(bytes); return true; } catch { return false; } };
  const check = (bytes) => {
    const at = small.malformed(put(A, bytes), bytes.length);
    assert.equal(at === bytes.length, valid(bytes), bytes.toString("hex"));
    assert(valid(bytes.subarray(0, at)), bytes.toString("hex"));
  };
  for (let first = 0x7f; first < 256; first++) {
    for (const second of [0, 0x7f, 0x80, 0x8f, 0x90, 0x9f, 0xa0, 0xbf, 0xc0]) {
      for (const rest of [[], [0x80], [0x80, 0xbf], [0x41, 0x80], [0xbf, 0x41]]) check(Buffer.from([first, second, ...rest]));
    }
  }
  const letters = ["a", "é", "語", "😀", "\u07ff", "\u0800", "\ud7ff", "\ue000", "\uffff", "\u{10ffff}"];
  for (let i = 0; i < 20_000; i++) {
    const bytes = Buffer.from(Array.from({ length: random(30) }, () => (random(2) ? "plain" : letters[random(letters.length)])).join(""));
    if (bytes.length > 0 && random(2)) bytes[random(bytes.length)] = random(256);
    check(bytes);
  }
});

test("XXH64 gives its published results, in one part or many", () => {
  const known = { "": 0xef46db3751d8e999n, a: 0xd24ec4f1a98c6e5bn, abc: 0x44bc2cf5ad770999n,
    "Nobody inspects the spammish repetition": 0xfbcea83c8a378bf1n };
  for (const [input, sum] of Object.entries(known)) {
    assert.equal(BigInt.asUintN(64, small.hash(put(A, Buffer.from(input)), BigInt(input.length), 0n)), sum, input);
  }
  for (let length = 0; length < 200; length++) {
    put(A, Buffer.from(Array.from({ length }, () => random(256))));
    small.hash_new(B, 5n);
    for (let at = 0; at < length; ) {
      const part = Math.min(random(50), length - at);
      small.hash_add(B, A + at, BigInt(part));
      at += part;
    }
    assert.equal(small.hash_end(B), small.hash(A, BigInt(length), 5n), String(length));
  }
});
