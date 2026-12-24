import { type Connection, connectWith } from "../../node/src/api/connection.js";
import { Engine, type Files } from "./engine.js";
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

/** A `.wasm` file: where to fetch it, a response holding it, its bytes, or the compiled module. */
export type ModuleSource = string | URL | Response | Promise<Response> | BufferSource | WebAssembly.Module;

/** A module that is compiled when first asked for, and asked for again if that failed. */
class Loaded {
  private module: Promise<WebAssembly.Module> | undefined;
  constructor(private source: () => ModuleSource) {}
  readonly get = async (): Promise<WebAssembly.Module> => {
    this.module ??= compile(this.source());
    try {
      return await this.module;
    } catch (error) {
      this.module = undefined;
      throw error;
    }
  };
  from(source: ModuleSource): void {
    this.source = () => source;
    this.module = undefined;
  }
}

const core = new Loaded(() => new URL("./arterydb.wasm", import.meta.url));
const text = new Loaded(() => new URL("./arterydb-text.wasm", import.meta.url));
const extras = new Loaded(() => new URL("./arterydb-extras.wasm", import.meta.url));
const regex = new Loaded(() => new URL("./arterydb-regex.wasm", import.meta.url));
const files: Files = { text: text.get, extras: extras.get, regex: regex.get };
const engines = new WeakMap<Store, Engine>();
const shared = new MemoryStorage();

/**
 * Loads the engine from somewhere other than beside this script. Call it before the first `connect`.
 * Edge runtimes, which compile modules when you deploy, pass the modules they import.
 *
 * `more` has `arterydb-text.wasm`, `arterydb-extras.wasm` and `arterydb-regex.wasm`, which are only loaded
 * when a call needs them. Those not given are looked for beside this script.
 */
export async function init(source: ModuleSource, more: { text?: ModuleSource; extras?: ModuleSource; regex?: ModuleSource } = {}): Promise<void> {
  core.from(source);
  if (more.text !== undefined) text.from(more.text);
  if (more.extras !== undefined) extras.from(more.extras);
  if (more.regex !== undefined) regex.from(more.regex);
  await core.get();
}

/** Loads all files of the engine now, so that no later call needs the network. */
export async function preload(): Promise<void> {
  await Promise.all([core.get(), text.get(), extras.get(), regex.get()]);
}

/** Opens a directory of tables, creating it if it is missing. */
export async function connect(uri: string | ConnectOptions, options?: Omit<ConnectOptions, "uri">): Promise<Connection> {
  const { uri: path, storage = shared } = typeof uri === "string" ? { uri, ...options } : uri;
  const compiled = await core.get();
  let engine = engines.get(storage);
  if (!engine?.running) {
    engine = new Engine(compiled, storage, files);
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
    if (!response.ok) throw new Error(`Could not load the engine: ${response.status} from ${response.url}`);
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
