import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { availableParallelism } from "node:os";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { Changes, Driver } from "./api/driver.js";
import { ArteryError, errorOf } from "./api/errors.js";
import { History, type HistoryDriver } from "./api/versions.js";

const ABI_VERSION = 1;
/** So that a few slow calls, such as `optimize`, leave room for searches on a small machine. */
const LEAST_THREADS = 4;

/** What a call answers. Calls that change rows or columns answer the version that they made, too. */
type Answer = bigint | Uint8Array;

/** `native/addon.c`. A failed `run` rejects with `[status, message]`. */
interface Addon {
  load(path: string, threads: number): number;
  run(op: number, handle: bigint, a: Uint8Array | null, b: Uint8Array | null): Promise<Answer | [Answer, bigint]>;
}

/** The numbers are shared with `native/addon.c`. */
const Op = {
  connect: 0, disconnect: 1, tableNames: 2, createTable: 3, openTable: 4, dropTable: 5, closeTable: 6,
  schema: 7, add: 8, delete: 9, count: 10, optimize: 11, createIndex: 12, search: 13, searchVector: 14,
  verify: 15, replaceTable: 16, update: 17, merge: 18, changeColumns: 19,
  optimizeOnly: 20, clean: 21, version: 22, versions: 23, openVersion: 24, restore: 25, tag: 26, setAutoOptimize: 27, indexStats: 28,
  currentBranch: 29, branches: 30, createBranch: 31, checkoutBranch: 32, deleteBranch: 33, branchDiff: 34, branchCherryPick: 35,
  connectWith: 36, setVerifyOnOpen: 37,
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

const encoder = new TextEncoder();
const utf8 = (text: string): Uint8Array => encoder.encode(text);
const json = (bytes: Answer) => JSON.parse(new TextDecoder().decode(bytes as Uint8Array));
/** A number as the addon takes one: eight bytes in this machine's order. */
const eight = (n: number): Uint8Array => new Uint8Array(new BigUint64Array([BigInt(n)]).buffer);

/** What waits for the calls made before it on the same handle, and what later calls wait for. */
interface Queue {
  /** The last call that changed something. */
  change: Promise<void>;
  /** Every call so far. */
  all: Promise<void>;
}

/** Ops that change nothing a later call could see, so nothing waits for them. */
const FREE: ReadonlySet<number> = new Set([
  Op.schema, Op.count, Op.search, Op.searchVector, Op.optimize, Op.optimizeOnly, Op.verify, Op.version, Op.versions, Op.openVersion, Op.indexStats,
  Op.currentBranch, Op.branches, Op.branchDiff,
]);

/**
 * Calls the engine on the threads of `native/addon.c`. A call sees every change made before it, awaited or not,
 * and closing waits for everything. Otherwise calls run side by side, also with `optimize`.
 */
export class NativeDriver implements Driver, HistoryDriver {
  readonly history = new History(this);
  private readonly addon: Addon;
  /** For each handle with calls that have not ended. */
  private readonly busy = new Map<bigint, Queue>();

  constructor() {
    this.addon = createRequire(import.meta.url)(here("../lib/arterydb.node")) as Addon;
    const path = findLibrary();
    const version = this.addon.load(path, Math.max(availableParallelism(), LEAST_THREADS));
    if (version !== ABI_VERSION) throw new Error(`${path} has ABI version ${version}, expected ${ABI_VERSION}`);
  }

  private run(op: number, handle: bigint, a: Uint8Array | null = null, b: Uint8Array | null = null) {
    const start = () => this.addon.run(op, handle, a, b);
    const before = this.busy.get(handle);
    const waitFor = op === Op.closeTable || op === Op.disconnect ? before?.all : before?.change;
    const result = (waitFor ? waitFor.then(start) : start()).catch((why: unknown) => {
      throw Array.isArray(why) ? errorOf(why[0], why[1]) : why;
    });
    if (handle !== 0n) {
      const ended = result.then(() => {}, () => {});
      const queue: Queue = {
        change: FREE.has(op) ? before?.change ?? Promise.resolve() : ended,
        all: before ? Promise.all([before.all, ended]).then(() => {}) : ended,
      };
      this.busy.set(handle, queue);
      void queue.all.then(() => {
        if (this.busy.get(handle) === queue) this.busy.delete(handle);
      });
    }
    return result;
  }

  private async number(op: number, handle: bigint, a?: Uint8Array, b?: Uint8Array): Promise<bigint> {
    return (await this.run(op, handle, a, b)) as bigint;
  }

  private async bytes(op: number, handle: bigint, a?: Uint8Array, b?: Uint8Array): Promise<Uint8Array> {
    return (await this.run(op, handle, a, b)) as Uint8Array;
  }

  private async change(op: number, table: bigint, a: Uint8Array, b?: Uint8Array): Promise<{ answer: Answer; version: number }> {
    const [answer, version] = (await this.run(op, table, a, b)) as [Answer, bigint];
    return { answer, version: Number(version) };
  }

  resolve(uri: string): string {
    if (uri.startsWith("file://")) return fileURLToPath(uri);
    if (uri.startsWith("s3://")) return uri;
    if (/^[a-z][a-z0-9+.-]+:\/\//i.test(uri)) {
      throw new ArteryError("Unsupported", `ArteryDB opens local paths, file:// and s3://, not ${uri}`);
    }
    return resolve(uri);
  }

  connect(path: string, storageOptions?: Record<string, string>): Promise<bigint> {
    if (storageOptions !== undefined || path.startsWith("s3://")) {
      return this.number(Op.connectWith, 0n, utf8(path), utf8(JSON.stringify(storageOptions ?? {})));
    }
    return this.number(Op.connect, 0n, utf8(path));
  }
  async setAutoOptimize(db: bigint, on: boolean): Promise<void> {
    await this.run(Op.setAutoOptimize, db, eight(Number(on)));
  }
  async setVerifyOnOpen(db: bigint, on: boolean): Promise<void> {
    await this.run(Op.setVerifyOnOpen, db, eight(Number(on)));
  }
  async disconnect(db: bigint): Promise<void> {
    await this.run(Op.disconnect, db);
  }
  async tableNames(db: bigint): Promise<string[]> {
    return json(await this.bytes(Op.tableNames, db));
  }
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.number(Op.createTable, db, utf8(name), arrow);
  }
  replaceTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.number(Op.replaceTable, db, utf8(name), arrow);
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
  async add(table: bigint, arrow: Uint8Array): Promise<number> {
    return (await this.change(Op.add, table, arrow)).version;
  }
  async delete(table: bigint, where: string): Promise<{ deleted: number; version: number }> {
    const { answer, version } = await this.change(Op.delete, table, utf8(where));
    return { deleted: Number(answer), version };
  }
  async update(table: bigint, options: string, arrow: Uint8Array): Promise<Changes> {
    const { answer, version } = await this.change(Op.update, table, utf8(options), arrow);
    return { ...json(answer), version };
  }
  async merge(table: bigint, options: string, arrow: Uint8Array): Promise<Changes> {
    const { answer, version } = await this.change(Op.merge, table, utf8(options), arrow);
    return { ...json(answer), version };
  }
  async changeColumns(table: bigint, options: string, arrow: Uint8Array): Promise<number> {
    return (await this.change(Op.changeColumns, table, utf8(options), arrow)).version;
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
  async optimizeOnly(table: bigint): Promise<void> {
    await this.run(Op.optimizeOnly, table);
  }
  async clean(table: bigint, age: number): Promise<void> {
    await this.run(Op.clean, table, eight(age));
  }
  async version(table: bigint): Promise<number> {
    return Number(await this.number(Op.version, table));
  }
  async versions(table: bigint): ReturnType<HistoryDriver["versions"]> {
    return json(await this.bytes(Op.versions, table));
  }
  openVersion(table: bigint, version: number): Promise<bigint> {
    return this.number(Op.openVersion, table, eight(version));
  }
  async restore(table: bigint, version: number): Promise<void> {
    await this.run(Op.restore, table, eight(version));
  }
  async tag(table: bigint, options: string): Promise<void> {
    await this.run(Op.tag, table, utf8(options));
  }
  async createIndex(table: bigint, options: string): Promise<void> {
    await this.run(Op.createIndex, table, utf8(options));
  }
  async indexStats(table: bigint, name: string): Promise<string> {
    return new TextDecoder().decode(await this.bytes(Op.indexStats, table, utf8(name)));
  }
  async currentBranch(table: bigint): Promise<string | null> {
    return json(await this.bytes(Op.currentBranch, table));
  }
  async branches(table: bigint) {
    return json(await this.bytes(Op.branches, table));
  }
  createBranch(table: bigint, options: string): Promise<bigint> {
    return this.number(Op.createBranch, table, utf8(options));
  }
  checkoutBranch(table: bigint, options: string): Promise<bigint> {
    return this.number(Op.checkoutBranch, table, utf8(options));
  }
  async deleteBranch(table: bigint, name: string): Promise<void> {
    await this.run(Op.deleteBranch, table, utf8(name));
  }
  async branchDiff(table: bigint, branch: string): Promise<Record<string, unknown>> {
    return json(await this.bytes(Op.branchDiff, table, utf8(JSON.stringify({ branch }))));
  }
  async branchCherryPick(table: bigint, branch: string, dryRun: boolean): Promise<Record<string, unknown>> {
    return json(await this.bytes(Op.branchCherryPick, table, utf8(JSON.stringify({ branch, dry_run: dryRun }))));
  }
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array> {
    if (!vector) return this.bytes(Op.search, table, utf8(query));
    const raw = new Uint8Array(vector.buffer, vector.byteOffset, vector.byteLength);
    return this.bytes(Op.searchVector, table, utf8(query), raw);
  }
}
