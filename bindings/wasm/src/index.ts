import { type Connection, connectWith } from "../../node/src/api/connection.js";
import { Engine } from "./engine.js";
import type { Store } from "./files.js";
import { MemoryStorage } from "./memory.js";
import type { BrowserStorage } from "./opfs.js";

export * from "../../node/src/api/index.js";
export { MemoryStorage } from "./memory.js";
export { BrowserStorage } from "./opfs.js";

export interface ConnectOptions {
  /** The directory, within `storage`, that holds the tables. */
  uri: string;
  /**
   * Where files live. Without it they are in memory, shared by every connection in this page or
   * worker and gone when it closes.
   */
  storage?: MemoryStorage | BrowserStorage;
}

/** `arterydb.wasm`: where to fetch it, a response holding it, its bytes, or the compiled module. */
export type ModuleSource = string | URL | Response | Promise<Response> | BufferSource | WebAssembly.Module;

let module: Promise<WebAssembly.Module> | undefined;
const engines = new WeakMap<Store, Engine>();
const shared = new MemoryStorage();

/**
 * Loads the engine from somewhere other than beside this script. Call it before the first `connect`.
 * Edge runtimes, which compile modules when you deploy, pass the module they import.
 */
export async function init(source: ModuleSource): Promise<void> {
  const loading = compile(source);
  module = loading;
  await loading;
}

/** Opens a directory of tables, creating it if it is missing. */
export async function connect(uri: string | ConnectOptions, options?: Omit<ConnectOptions, "uri">): Promise<Connection> {
  const { uri: path, storage = shared } = typeof uri === "string" ? { uri, ...options } : uri;
  module ??= compile(new URL("./arterydb.wasm", import.meta.url));
  let compiled: WebAssembly.Module;
  try {
    compiled = await module;
  } catch (error) {
    module = undefined; // So that connecting again tries again.
    throw error;
  }
  let engine = engines.get(storage);
  if (!engine?.running) {
    engine = new Engine(compiled, storage);
    engines.set(storage, engine);
  }
  return connectWith(engine, path);
}

async function compile(source: ModuleSource): Promise<WebAssembly.Module> {
  if (source instanceof WebAssembly.Module) return source;
  if (typeof source === "string" || source instanceof URL) {
    const url = String(source);
    // Node's fetch does not read files.
    if (url.startsWith("file:")) return WebAssembly.compile(await readFile(new URL(url)));
    return compile(fetch(url));
  }
  if (source instanceof Promise || source instanceof Response) {
    const response = await source;
    if (!response.ok) throw new Error(`Could not load arterydb.wasm: ${response.status} from ${response.url}`);
    const streams = response.headers.get("content-type") === "application/wasm";
    return streams ? WebAssembly.compileStreaming(response) : WebAssembly.compile(await response.arrayBuffer());
  }
  return WebAssembly.compile(source as BufferSource);
}

async function readFile(url: URL): Promise<BufferSource> {
  const { process } = globalThis as { process?: { getBuiltinModule?(name: string): any } };
  const fs = process?.getBuiltinModule?.("node:fs/promises");
  if (!fs) throw new Error(`Cannot read ${url}; pass the module to init`);
  return fs.readFile(url);
}
