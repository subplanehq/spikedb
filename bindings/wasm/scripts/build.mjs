// Bundles the package into one script beside the module that tools/build.sh made, which Binaryen
// shrinks first, and reports their size against the README's target.
import { execFileSync } from "node:child_process";
import { readFileSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { build } from "esbuild";
import { sorted } from "./data.mjs";
import { named } from "./order.mjs";
import { split } from "./split.mjs";

const TARGET = 150_000;
const at = (path) => fileURLToPath(new URL(path, import.meta.url));

await build({
  entryPoints: [at("../src/index.ts")],
  outfile: at("../dist/index.js"),
  bundle: true,
  minify: true,
  sourcemap: true,
  format: "esm",
  target: "es2022",
  external: ["apache-arrow"],
});
const binaryen = (tool, from, to, ...passes) => execFileSync(process.execPath, [
  at(`../node_modules/binaryen/bin/${tool}`),
  ...["simd", "bulk-memory", "nontrapping-float-to-int", "sign-ext", "mutable-globals"].map((name) => `--enable-${name}`),
  from, ...passes, "-o", to,
], { stdio: "inherit" });

const whole = at("../dist/whole.wasm");
const text = at("../dist/whole.wat");
const { module: linked, ranges } = sorted(readFileSync(at("../../../target/arterydb.wasm")));
writeFileSync(whole, linked);
binaryen(
  "wasm-opt", whole, whole, "-g",
  // Nothing lives in the first kilobyte, the far end of the stack, so an address plus a small constant
  // never wraps around and can go into the load itself. Do not add --ignore-implicit-traps or
  // --traps-never-happen: they move loads ahead of the checks that keep them in bounds.
  "--low-memory-unused", "--one-caller-inline-max-function-size=0",
  "-Oz", "--flatten", "--rereloop", "-Oz", "-Oz",
);
binaryen("wasm-dis", whole, text);
// The C ABI has more, such as old versions of a table, which are not kept here.
const script = readFileSync(at("../src/engine.ts"), "utf8");
const isUsed = (name) => new RegExp(`^  ${name}\\b`, "m").test(script);
const files = { core: "arterydb.wasm", text: "arterydb-text.wasm", extras: "arterydb-extras.wasm", regex: "arterydb-regex.wasm" };
for (const [file, part] of Object.entries(split(readFileSync(text, "utf8"), ranges, isUsed))) {
  const module = at(`../dist/${files[file]}`);
  writeFileSync(text, part);
  binaryen("wasm-as", text, module);
  writeFileSync(module, named(readFileSync(module)));
  binaryen("wasm-opt", module, module, "--reorder-functions-by-name"); // Which also drops the names.
}
rmSync(whole);
rmSync(text);

const size = (file) => gzipSync(readFileSync(at(`../dist/${file}`)), { level: 9 }).length;
const [bundle, engine, search, extras, regex] = ["index.js", ...Object.values(files)].map(size);
console.log(`gzipped: ${engine} bytes of WebAssembly + ${bundle} of JavaScript = ${engine + bundle} (target ${TARGET}), and when needed ${search} for text search, ${extras} of extras and ${regex} for regular expressions`);
