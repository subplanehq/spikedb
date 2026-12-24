// Bundles the package into one script beside the module that tools/build.sh made, which Binaryen
// shrinks first, and reports their size against the README's target.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { build } from "esbuild";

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
// Functions with the same name but other types are nearly the same code, and gzip finds what repeats
// only within 32 KB, so sorting by name puts them side by side. Names are then dropped.
execFileSync(process.execPath, [
  at("../node_modules/binaryen/bin/wasm-opt"),
  ...["simd", "bulk-memory", "nontrapping-float-to-int", "sign-ext", "mutable-globals"].map((name) => `--enable-${name}`),
  // Nothing lives in the first kilobyte, the far end of the stack, so an address plus a small constant
  // never wraps around and can go into the load itself. Do not add --ignore-implicit-traps or
  // --traps-never-happen: they move loads ahead of the checks that keep them in bounds.
  "--low-memory-unused", "--one-caller-inline-max-function-size=0",
  at("../../../target/arterydb.wasm"), "-Oz", "--flatten", "--rereloop", "-Oz", "-Oz", "--reorder-functions-by-name", "-o", at("../dist/arterydb.wasm"),
], { stdio: "inherit" });

const size = (file) => gzipSync(readFileSync(at(`../dist/${file}`)), { level: 9 }).length;
const [script, module] = [size("index.js"), size("arterydb.wasm")];
console.log(`gzipped: ${module} bytes of WebAssembly + ${script} of JavaScript = ${module + script} (target ${TARGET})`);
