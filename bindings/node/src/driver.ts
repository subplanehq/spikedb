import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { Driver } from "./api/driver.js";
import { ArteryError, errorOf } from "./api/errors.js";

const ABI_VERSION = 1;

/** `native/addon.c`. A failed `run` rejects with `[status, message]`. */
interface Addon {
  load(path: string): number;
  run(op: number, handle: bigint, a: Uint8Array | null, b: Uint8Array | null): Promise<bigint | Uint8Array>;
}

/** The numbers are shared with `native/addon.c`. */
const Op = {
  connect: 0, disconnect: 1, tableNames: 2, createTable: 3, openTable: 4, dropTable: 5, closeTable: 6,
  schema: 7, add: 8, delete: 9, count: 10, optimize: 11, createIndex: 12, search: 13, searchVector: 14,
  verify: 15,
} as const;

const here = (path: string): string => fileURLToPath(new URL(path, import.meta.url));

function findLibrary(): string {
  const override = process.env.ARTERYDB_LIBRARY;
  if (override) return resolve(override);
  const names: Partial<Record<NodeJS.Platform, string>> = { darwin: "libarterydb.dylib", win32: "arterydb.dll" };
  const name = names[process.platform] ?? "libarterydb.so";
  const found = [here(`../lib/${name}`), here(`../../../target/${name}`)].find(existsSync);
  if (!found) throw new Error(`${name} not found; run tools/build.sh or set ARTERYDB_LIBRARY`);
  return found;
}

const utf8 = (text: string): Uint8Array => new TextEncoder().encode(text);

/** Calls the engine on Node's worker threads, one call at a time for each handle. */
export class NativeDriver implements Driver {
  private readonly addon: Addon;
  /** The last call queued for each handle that has one. */
  private readonly busy = new Map<bigint, Promise<unknown>>();

  constructor() {
    this.addon = createRequire(import.meta.url)(here("../lib/arterydb.node")) as Addon;
    const path = findLibrary();
    const version = this.addon.load(path);
    if (version !== ABI_VERSION) throw new Error(`${path} has ABI version ${version}, expected ${ABI_VERSION}`);
  }

  private run(op: number, handle: bigint, a: Uint8Array | null = null, b: Uint8Array | null = null) {
    const start = () => this.addon.run(op, handle, a, b);
    const before = this.busy.get(handle);
    const result = (before ? before.then(start) : start()).catch((why: unknown) => {
      throw Array.isArray(why) ? errorOf(why[0], why[1]) : why;
    });
    if (handle !== 0n) {
      const settled: Promise<void> = result.then(() => {}, () => {}).then(() => {
        if (this.busy.get(handle) === settled) this.busy.delete(handle);
      });
      this.busy.set(handle, settled);
    }
    return result;
  }

  private async number(op: number, handle: bigint, a?: Uint8Array, b?: Uint8Array): Promise<bigint> {
    return (await this.run(op, handle, a, b)) as bigint;
  }

  private async bytes(op: number, handle: bigint, a?: Uint8Array, b?: Uint8Array): Promise<Uint8Array> {
    return (await this.run(op, handle, a, b)) as Uint8Array;
  }

  resolve(uri: string): string {
    if (uri.startsWith("file://")) return fileURLToPath(uri);
    if (/^[a-z][a-z0-9+.-]+:\/\//i.test(uri)) {
      throw new ArteryError("Unsupported", `ArteryDB opens directories on this machine, not ${uri}`);
    }
    return resolve(uri);
  }

  connect(path: string): Promise<bigint> {
    return this.number(Op.connect, 0n, utf8(path));
  }
  async disconnect(db: bigint): Promise<void> {
    await this.run(Op.disconnect, db);
  }
  async tableNames(db: bigint): Promise<string[]> {
    return JSON.parse(new TextDecoder().decode(await this.bytes(Op.tableNames, db)));
  }
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.number(Op.createTable, db, utf8(name), arrow);
  }
  openTable(db: bigint, name: string): Promise<bigint> {
    return this.number(Op.openTable, db, utf8(name));
  }
  async dropTable(db: bigint, name: string): Promise<void> {
    await this.run(Op.dropTable, db, utf8(name));
  }
  async closeTable(table: bigint): Promise<void> {
    await this.run(Op.closeTable, table);
  }
  schema(table: bigint): Promise<Uint8Array> {
    return this.bytes(Op.schema, table);
  }
  async add(table: bigint, arrow: Uint8Array): Promise<void> {
    await this.run(Op.add, table, arrow);
  }
  async delete(table: bigint, where: string): Promise<number> {
    return Number(await this.number(Op.delete, table, utf8(where)));
  }
  async count(table: bigint, where: string): Promise<number> {
    return Number(await this.number(Op.count, table, utf8(where)));
  }
  async verify(table: bigint): Promise<void> {
    await this.run(Op.verify, table);
  }
  async optimize(table: bigint): Promise<void> {
    await this.run(Op.optimize, table);
  }
  async createIndex(table: bigint, options: string): Promise<void> {
    await this.run(Op.createIndex, table, utf8(options));
  }
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array> {
    if (!vector) return this.bytes(Op.search, table, utf8(query));
    const raw = new Uint8Array(vector.buffer, vector.byteOffset, vector.byteLength);
    return this.bytes(Op.searchVector, table, utf8(query), raw);
  }
}
