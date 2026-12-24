import type { Changes, Driver, Versions } from "../../node/src/api/driver.js";
import { ArteryError, errorOf } from "../../node/src/api/errors.js";
import { FileSystem, imports, normal, type Store } from "./files.js";

const ABI_VERSION = 1;

type Num = number;
type Handle = bigint;

/** What the module exports. Pointers and lengths are 32 bits and handles 64; every output is 64. */
interface Exports {
  memory: WebAssembly.Memory;
  __wasm_call_ctors?(): void;
  blood_alloc(size: Num, align: Num): Num;
  blood_free(at: Num, size: Num): void;
  artery_abi_version(): Num;
  artery_last_error(out: Num, cap: Num): Num;
  artery_connect(path: Num, length: Num, db: Num): Num;
  artery_disconnect(db: Handle): Num;
  artery_table_names(db: Handle, result: Num): Num;
  artery_create_table(db: Handle, name: Num, nameLength: Num, arrow: Num, arrowLength: Num, table: Num): Num;
  artery_replace_table(db: Handle, name: Num, nameLength: Num, arrow: Num, arrowLength: Num, table: Num): Num;
  artery_open_table(db: Handle, name: Num, nameLength: Num, table: Num): Num;
  artery_drop_table(db: Handle, name: Num, nameLength: Num): Num;
  artery_table_close(table: Handle): Num;
  artery_table_schema(table: Handle, result: Num): Num;
  artery_table_add(table: Handle, arrow: Num, arrowLength: Num): Num;
  artery_table_delete(table: Handle, where: Num, whereLength: Num, deleted: Num): Num;
  artery_table_update(table: Handle, options: Num, optionsLength: Num, arrow: Num, arrowLength: Num, result: Num): Num;
  artery_table_merge(table: Handle, options: Num, optionsLength: Num, arrow: Num, arrowLength: Num, result: Num): Num;
  artery_table_change_columns(table: Handle, options: Num, optionsLength: Num, arrow: Num, arrowLength: Num): Num;
  artery_table_count(table: Handle, where: Num, whereLength: Num, rows: Num): Num;
  artery_table_optimize(table: Handle): Num;
  artery_table_version(table: Handle, version: Num): Num;
  artery_table_verify(table: Handle): Num;
  artery_table_create_index(table: Handle, options: Num, optionsLength: Num): Num;
  artery_table_search(table: Handle, query: Num, queryLength: Num, result: Num): Num;
  artery_table_search_vector(
    table: Handle, query: Num, queryLength: Num, vector: Num, dim: Num, result: Num,
  ): Num;
  artery_result_data(result: Handle, length: Num): Num;
  artery_result_free(result: Handle): Num;
  /** Says whether the extras are there, and returns whether a call has missed them since the last time. */
  artery_extras(there: Num): Num;
}

const noVersions = (): ArteryError => new ArteryError("Unsupported", "In a browser a table has only its newest version");

/** One running copy of the engine, over one store. Calls run to completion, so they never overlap. */
export class Engine implements Driver {
  private readonly fs: FileSystem;
  private readonly wasm: Exports;
  private readonly env: WebAssembly.ModuleImports;
  private stopped: ArteryError | null = null;
  /** The extras on their way, which later calls wait for so that calls keep their order. */
  private coming: Promise<void> | null = null;

  /** `extras` loads the module's other file, which has what most pages never use. */
  constructor(
    module: WebAssembly.Module,
    private readonly store: Store,
    private readonly extras: () => Promise<WebAssembly.Module>,
  ) {
    this.fs = new FileSystem(store);
    let memory: WebAssembly.Memory;
    this.env = imports(this.fs, () => memory);
    this.wasm = new WebAssembly.Instance(module, { env: this.env }).exports as unknown as Exports;
    memory = this.wasm.memory;
    this.wasm.__wasm_call_ctors?.();
    const version = this.wasm.artery_abi_version();
    if (version !== ABI_VERSION) throw new Error(`arterydb.wasm has ABI version ${version}, expected ${ABI_VERSION}`);
  }

  /** False after an internal error, when the module's memory can no longer be trusted. */
  get running(): boolean {
    return this.stopped === null;
  }

  /**
   * Copies `inputs` into the module's memory and makes one call with their positions and that of
   * eight bytes for its output, which this returns. Eight more after them are free for `run` to use.
   */
  private async call(
    inputs: (string | Uint8Array)[],
    run: (at: number[], length: number[], out: number) => number,
  ): Promise<bigint> {
    if (this.stopped) throw this.stopped;
    await this.store.prepare();
    while (this.coming) await this.coming.catch(() => {});
    if (this.stopped) throw this.stopped;
    const bytes = inputs.map((input) => (typeof input === "string" ? new TextEncoder().encode(input) : input));
    const held: [at: number, size: number][] = [];
    const reserve = (size: number): number => {
      const at = this.wasm.blood_alloc(size, 16) >>> 0;
      if (at === 0) throw new ArteryError("Invalid", "There is not enough memory for this call");
      held.push([at, size]);
      return at;
    };
    try {
      const out = reserve(16);
      const at = bytes.map((part) => (part.length === 0 ? 0 : reserve(part.length)));
      const memory = new Uint8Array(this.wasm.memory.buffer);
      memory.fill(0, out, out + 16);
      bytes.forEach((part, i) => memory.set(part, at[i]));
      const lengths = bytes.map((part) => part.length);
      let status = run(at, lengths, out);
      // A call that misses the extras has done nothing yet, so it can be made again.
      if (status !== 0 && this.wasm.artery_extras(0)) {
        this.coming = this.addExtras().finally(() => (this.coming = null));
        await this.coming;
        status = run(at, lengths, out);
      }
      if (status !== 0) throw errorOf(status, this.lastError(reserve));
      return new DataView(this.wasm.memory.buffer).getBigUint64(out, true);
    } catch (error) {
      if (error instanceof ArteryError) throw error;
      // Anything else came from inside the module. As after a crash, only what is on disk counts.
      this.stopped = new ArteryError("Trap", `The engine stopped on an internal error (${String(error)}); connect again`);
      this.fs.closeAll();
      throw this.stopped;
    } finally {
      if (this.running) for (const [at, size] of held) this.wasm.blood_free(at, size);
    }
  }

  private async addExtras(): Promise<void> {
    try {
      const module = await this.extras();
      if (!WebAssembly.Module.imports(module).some((wanted) => wanted.module === "core")) throw new Error("this is another file");
      await WebAssembly.instantiate(module, { env: this.env, core: this.wasm as unknown as WebAssembly.ModuleImports });
    } catch (error) {
      // Not being there and being of another version than the core both end here.
      throw new ArteryError(
        "Io",
        `This call needs arterydb-extras.wasm, which could not be loaded (${String(error)}). ` +
          "It belongs beside arterydb.wasm, from the same version; pass it to init() if it is elsewhere",
      );
    }
    this.wasm.artery_extras(1);
  }

  private lastError(reserve: (size: number) => number): string {
    const length = this.wasm.artery_last_error(0, 0) >>> 0;
    if (length === 0) return "";
    const at = reserve(length);
    this.wasm.artery_last_error(at, length);
    return new TextDecoder().decode(new Uint8Array(this.wasm.memory.buffer, at, length));
  }

  /** As `call`, for functions whose output is a result to read and free. */
  private async bytes(
    inputs: (string | Uint8Array)[],
    run: (at: number[], length: number[], out: number) => number,
  ): Promise<Uint8Array> {
    let copy = new Uint8Array(0);
    await this.call(inputs, (at, length, out) => {
      const status = run(at, length, out);
      if (status !== 0) return status;
      const result = new DataView(this.wasm.memory.buffer).getBigUint64(out, true);
      const data = this.wasm.artery_result_data(result, out) >>> 0;
      const size = Number(new DataView(this.wasm.memory.buffer).getBigUint64(out, true));
      copy = new Uint8Array(this.wasm.memory.buffer, data, size).slice();
      return this.wasm.artery_result_free(result);
    });
    return copy;
  }

  /** Makes a call that changes `table`, and answers the version that it made as well. */
  private async change<T>(
    table: bigint,
    make: (then: (status: number, out: number) => number) => Promise<T>,
  ): Promise<{ answer: T; version: number }> {
    let version = 0;
    // Before any other call, which could change the table again.
    const answer = await make((status, out) => {
      if (status !== 0 || (status = this.wasm.artery_table_version(table, out + 8)) !== 0) return status;
      version = Number(new DataView(this.wasm.memory.buffer).getBigUint64(out + 8, true));
      return 0;
    });
    return { answer, version };
  }

  resolve(uri: string): string {
    if (/^[a-z][a-z0-9+.-]+:\/\//i.test(uri)) {
      throw new ArteryError("Unsupported", `ArteryDB opens a directory in its own storage, not ${uri}`);
    }
    return normal(uri);
  }

  connect(path: string): Promise<bigint> {
    return this.call([path], ([p], [n], out) => this.wasm.artery_connect(p!, n!, out));
  }
  async disconnect(db: bigint): Promise<void> {
    await this.call([], () => this.wasm.artery_disconnect(db));
  }
  async tableNames(db: bigint): Promise<string[]> {
    const json = await this.bytes([], (_at, _n, out) => this.wasm.artery_table_names(db, out));
    return JSON.parse(new TextDecoder().decode(json));
  }
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.call([name, arrow], (at, n, out) => this.wasm.artery_create_table(db, at[0]!, n[0]!, at[1]!, n[1]!, out));
  }
  replaceTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.call([name, arrow], (at, n, out) => this.wasm.artery_replace_table(db, at[0]!, n[0]!, at[1]!, n[1]!, out));
  }
  openTable(db: bigint, name: string): Promise<bigint> {
    return this.call([name], ([p], [n], out) => this.wasm.artery_open_table(db, p!, n!, out));
  }
  async dropTable(db: bigint, name: string): Promise<void> {
    await this.call([name], ([p], [n]) => this.wasm.artery_drop_table(db, p!, n!));
  }
  async closeTable(table: bigint): Promise<void> {
    // A stopped engine has closed everything already.
    if (this.running) await this.call([], () => this.wasm.artery_table_close(table));
  }
  schema(table: bigint): Promise<Uint8Array> {
    return this.bytes([], (_at, _n, out) => this.wasm.artery_table_schema(table, out));
  }
  async add(table: bigint, arrow: Uint8Array): Promise<number> {
    return (await this.change(table, (then) =>
      this.call([arrow], ([p], [n], out) => then(this.wasm.artery_table_add(table, p!, n!), out)))).version;
  }
  async delete(table: bigint, where: string): Promise<{ deleted: number; version: number }> {
    const { answer, version } = await this.change(table, (then) =>
      this.call([where], ([p], [n], out) => then(this.wasm.artery_table_delete(table, p!, n!, out), out)));
    return { deleted: Number(answer), version };
  }
  async update(table: bigint, options: string, arrow: Uint8Array): Promise<Changes> {
    const { answer, version } = await this.change(table, (then) =>
      this.bytes([options, arrow], (at, n, out) =>
        then(this.wasm.artery_table_update(table, at[0]!, n[0]!, at[1]!, n[1]!, out), out)));
    return { ...JSON.parse(new TextDecoder().decode(answer)), version };
  }
  async merge(table: bigint, options: string, arrow: Uint8Array): Promise<Changes> {
    const { answer, version } = await this.change(table, (then) =>
      this.bytes([options, arrow], (at, n, out) =>
        then(this.wasm.artery_table_merge(table, at[0]!, n[0]!, at[1]!, n[1]!, out), out)));
    return { ...JSON.parse(new TextDecoder().decode(answer)), version };
  }
  async changeColumns(table: bigint, options: string, arrow: Uint8Array): Promise<number> {
    return (await this.change(table, (then) =>
      this.call([options, arrow], (at, n, out) =>
        then(this.wasm.artery_table_change_columns(table, at[0]!, n[0]!, at[1]!, n[1]!), out)))).version;
  }
  async count(table: bigint, where: string): Promise<number> {
    return Number(await this.call([where], ([p], [n], out) => this.wasm.artery_table_count(table, p!, n!, out)));
  }
  async optimize(table: bigint): Promise<void> {
    await this.call([], () => this.wasm.artery_table_optimize(table));
  }
  /** The module frees the space of old versions at once, so there are none to clean, open or name. */
  optimizeOnly(table: bigint): Promise<void> {
    return this.optimize(table);
  }
  async clean(): Promise<void> {}
  async version(table: bigint): Promise<number> {
    return Number(await this.call([], (_at, _n, out) => this.wasm.artery_table_version(table, out)));
  }
  async versions(): Promise<Versions> {
    throw noVersions();
  }
  async openVersion(): Promise<bigint> {
    throw noVersions();
  }
  async restore(): Promise<void> {
    throw noVersions();
  }
  async tag(): Promise<void> {
    throw noVersions();
  }
  async verify(table: bigint): Promise<void> {
    await this.call([], () => this.wasm.artery_table_verify(table));
  }
  async createIndex(table: bigint, options: string): Promise<void> {
    await this.call([options], ([p], [n]) => this.wasm.artery_table_create_index(table, p!, n!));
  }
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array> {
    if (!vector) return this.bytes([query], ([p], [n], out) => this.wasm.artery_table_search(table, p!, n!, out));
    const raw = new Uint8Array(vector.buffer, vector.byteOffset, vector.byteLength);
    return this.bytes([query, raw], (at, n, out) =>
      this.wasm.artery_table_search_vector(table, at[0]!, n[0]!, at[1]!, vector.length, out));
  }
}
