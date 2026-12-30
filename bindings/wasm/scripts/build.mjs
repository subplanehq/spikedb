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
  mangleProps: /^(wasm|fs|stopped|coming|parts|store|users|closing|forget|old|shared|overwrite|embed|driver|handle|isClosed|params|plain|wanted|skipped|rowId|rr|rq|range|source|view|used|widest|slot|dirs|cursor|blob|change|usable|tables|live|history|nextFd|bytes|bits|item|dim|signed|rows|table|vector|ref|refs|reserve|align|finish|root|pairs|string|size|flags|lock|options|allowedRowIds|project|pick|run|limitOf|load|valid|inside|offsets|sorted|zone|dir|openOne|needParent|running|closeAll|share|key|closeShared|withFields|release|use|grow|lastError|addFiles|withOld|kind|replaceNow|i8|i16|i32|i64|changeColumns|read|truncate|flush|reload)$/,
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
  "--low-memory-unused", "--one-caller-inline-max-function-size=0",
  "-Oz", "--flatten", "--rereloop", "-Oz", "-Oz",
);
binaryen("wasm-dis", whole, text);
const script = readFileSync(at("../src/engine.ts"), "utf8");
const isUsed = (name) => new RegExp(`^  ${name}\\b`, "m").test(script);
const files = { core: "arterydb.wasm", text: "arterydb-text.wasm", extras: "arterydb-extras.wasm", regex: "arterydb-regex.wasm" };
for (const [file, part] of Object.entries(split(readFileSync(text, "utf8"), ranges, isUsed))) {
  const module = at(`../dist/${files[file]}`);
  writeFileSync(text, part);
  binaryen("wasm-as", text, module);
  writeFileSync(module, named(readFileSync(module)));
  binaryen("wasm-opt", module, module, "--reorder-functions-by-name");
}
rmSync(whole);
rmSync(text);

const size = (file) => gzipSync(readFileSync(at(`../dist/${file}`)), { level: 9 }).length;
const [bundle, engine, search, extras, regex] = ["index.js", ...Object.values(files)].map(size);
const total = engine + bundle;
console.log(`gzipped: ${engine} bytes of WebAssembly + ${bundle} of JavaScript = ${total} (target ${TARGET}), and when needed ${search} for text search, ${extras} of extras and ${regex} for regular expressions`);
if (total >= TARGET) throw new Error(`gzipped engine and bundle are ${total} bytes, over the ${TARGET} byte budget`);
