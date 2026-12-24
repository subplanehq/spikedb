// Compiles the addon into lib/, and copies in the engine that tools/build.sh made.
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const at = (path) => fileURLToPath(new URL(path, import.meta.url));
const mac = process.platform === "darwin";
const headers = createRequire(import.meta.url)("node-api-headers").include_dir;

mkdirSync(at("../lib"), { recursive: true });
const flags = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared", "-fvisibility=hidden"];
const link = mac ? ["-undefined", "dynamic_lookup"] : ["-ldl"];
execFileSync(
  process.env.CC ?? "cc",
  [...flags, `-I${headers}`, at("../native/addon.c"), "-o", at("../lib/arterydb.node"), ...link],
  { stdio: "inherit" },
);

const engine = mac ? "libarterydb.dylib" : "libarterydb.so";
const built = at(`../../../target/${engine}`);
if (existsSync(built)) copyFileSync(built, at(`../lib/${engine}`));
