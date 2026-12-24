// Compiles the addon into lib/, and copies in the engine and its data, which tools/build.sh made.
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const at = (path) => fileURLToPath(new URL(path, import.meta.url));
const run = (command, args) => execFileSync(command, args, { stdio: "inherit" });
const { include_dir: headers, def_paths: defs } = createRequire(import.meta.url)("node-api-headers");

mkdirSync(at("../lib"), { recursive: true });
const flags = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", `-I${headers}`];
const files = [at("../native/addon.c"), "-o", at("../lib/arterydb.node")];
const unix = ["-fPIC", "-fvisibility=hidden"];
let engine = "libarterydb.so";
if (process.platform === "win32") {
  // A Windows library names where each function comes from, so the ones node.exe has need import
  // libraries. LLVM, which Blood needs too, makes them.
  engine = "arterydb.dll";
  const scratch = mkdtempSync(join(tmpdir(), "arterydb-"));
  const machine = process.arch === "arm64" ? "arm64" : "i386:x86-64";
  const libraries = [defs.js_native_api_def, defs.node_api_def].map((def, i) => {
    const library = join(scratch, `${i}.lib`);
    run("llvm-dlltool", ["-m", machine, "-d", def, "-l", library]);
    return library;
  });
  run(process.env.CC ?? "clang", [...flags, "-D_CRT_SECURE_NO_WARNINGS", ...files, ...libraries]);
  rmSync(scratch, { recursive: true });
} else if (process.platform === "darwin") {
  engine = "libarterydb.dylib";
  run(process.env.CC ?? "cc", [...flags, ...unix, ...files, "-undefined", "dynamic_lookup"]);
} else {
  run(process.env.CC ?? "cc", [...flags, ...unix, ...files, "-ldl"]);
}

// The engine looks for the data next to itself.
for (const name of [engine, "arterydb-icu-1.dat", "arterydb-icu-1.LICENSE.txt"]) {
  const built = at(`../../../target/${name}`);
  if (existsSync(built)) copyFileSync(built, at(`../lib/${name}`));
}
