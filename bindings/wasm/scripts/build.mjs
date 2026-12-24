// Bundles the package into one script beside the module that tools/build.sh made, and reports
// their size against the README's target.
import { copyFileSync, readFileSync } from "node:fs";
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
copyFileSync(at("../../../target/arterydb.wasm"), at("../dist/arterydb.wasm"));

const size = (file) => gzipSync(readFileSync(at(`../dist/${file}`)), { level: 9 }).length;
const [script, module] = [size("index.js"), size("arterydb.wasm")];
console.log(`gzipped: ${module} bytes of WebAssembly + ${script} of JavaScript = ${module + script} (target ${TARGET})`);
