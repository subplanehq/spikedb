// Bundles the package into one script beside the module that tools/build.sh made, which Binaryen
// shrinks first, and reports their size against the README's target.
import { execFileSync } from "node:child_process";
import { readFileSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { build } from "esbuild";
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
binaryen(
  "wasm-opt", at("../../../target/arterydb.wasm"), whole, "-g",
  // Nothing lives in the first kilobyte, the far end of the stack, so an address plus a small constant
  // never wraps around and can go into the load itself. Do not add --ignore-implicit-traps or
  // --traps-never-happen: they move loads ahead of the checks that keep them in bounds.
  "--low-memory-unused", "--one-caller-inline-max-function-size=0",
  "-Oz", "--flatten", "--rereloop", "-Oz", "-Oz",
);
binaryen("wasm-dis", whole, text);
const { core, extras } = split(readFileSync(text, "utf8"));
for (const [file, part] of [["arterydb.wasm", core], ["arterydb-extras.wasm", extras]]) {
  const module = at(`../dist/${file}`);
  writeFileSync(text, part);
  binaryen("wasm-as", text, module);
  writeFileSync(module, named(readFileSync(module)));
  binaryen("wasm-opt", module, module, "--reorder-functions-by-name"); // Which also drops the names.
}
rmSync(whole);
rmSync(text);

const size = (file) => gzipSync(readFileSync(at(`../dist/${file}`)), { level: 9 }).length;
const [script, engine, later] = [size("index.js"), size("arterydb.wasm"), size("arterydb-extras.wasm")];
console.log(`gzipped: ${engine} bytes of WebAssembly + ${script} of JavaScript = ${engine + script} (target ${TARGET}), and ${later} loaded when needed`);
