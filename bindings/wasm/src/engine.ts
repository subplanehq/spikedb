import type { Changes, Driver } from "../../node/src/api/driver.js";
import { SpikeError, errorOf } from "../../node/src/api/errors.js";
import { FileSystem, imports, normal, type Store } from "./files.js";

const ABI_VERSION = 1;

type Num = number;
type Handle = bigint;

interface Exports {
  memory: WebAssembly.Memory;
  __wasm_call_ctors?(): void;
  blood_alloc(size: Num, align: Num): Num;
  blood_free(at: Num, size: Num): void;
  spike_abi_version(): Num;
  spike_last_error(out: Num, cap: Num): Num;
  spike_connect(path: Num, length: Num, db: Num): Num;
  spike_disconnect(db: Handle): Num;
  spike_table_names(db: Handle, result: Num): Num;
  spike_create_table(db: Handle, name: Num, nameLength: Num, arrow: Num, arrowLength: Num, table: Num): Num;
  spike_replace_table(db: Handle, name: Num, nameLength: Num, arrow: Num, arrowLength: Num, table: Num): Num;
  spike_open_table(db: Handle, name: Num, nameLength: Num, table: Num): Num;
  spike_drop_table(db: Handle, name: Num, nameLength: Num): Num;
  spike_table_close(table: Handle): Num;
  spike_table_schema(table: Handle, result: Num): Num;
  spike_table_add(table: Handle, arrow: Num, arrowLength: Num): Num;
  spike_table_delete(table: Handle, where: Num, whereLength: Num, deleted: Num): Num;
  spike_table_update(table: Handle, options: Num, optionsLength: Num, arrow: Num, arrowLength: Num, result: Num): Num;
  spike_table_merge(table: Handle, options: Num, optionsLength: Num, arrow: Num, arrowLength: Num, result: Num): Num;
  spike_table_change_columns(table: Handle, options: Num, optionsLength: Num, arrow: Num, arrowLength: Num): Num;
  spike_table_count(table: Handle, where: Num, whereLength: Num, rows: Num): Num;
  spike_table_optimize(table: Handle): Num;
  spike_table_version(table: Handle, version: Num): Num;
  spike_table_verify(table: Handle): Num;
  spike_table_create_index(table: Handle, options: Num, optionsLength: Num): Num;
  spike_table_index_stats(table: Handle, name: Num, nameLength: Num, result: Num): Num;
  spike_table_search(table: Handle, query: Num, queryLength: Num, result: Num): Num;
  spike_table_search_vector(
    table: Handle, query: Num, queryLength: Num, vector: Num, dim: Num, result: Num,
  ): Num;
  spike_result_data(result: Handle, length: Num): Num;
  spike_result_free(result: Handle): Num;
  spike_parts(there: Num): Num;
}

const FILES = ["text", "extras", "regex"] as const;

/** Loads the files that `connect` does not. */
export type Files = Record<(typeof FILES)[number], () => Promise<WebAssembly.Module>>;

/** One running copy of the engine, over one store. Calls run to completion, so they never overlap. */
export class Engine implements Driver {
  private readonly fs: FileSystem;
  private readonly wasm: Exports;
  private readonly parts: WebAssembly.Imports = {};
  private stopped: SpikeError | null = null;
  private coming: Promise<void> | null = null;

  constructor(
    module: WebAssembly.Module,
    private readonly store: Store,
    private readonly files: Files,
  ) {
    this.fs = new FileSystem(store);
    let memory: WebAssembly.Memory;
    this.parts.env = imports(this.fs, () => memory);
    this.parts.core = new WebAssembly.Instance(module, this.parts).exports as WebAssembly.ModuleImports;
    this.wasm = this.parts.core as unknown as Exports;
    memory = this.wasm.memory;
    this.wasm.__wasm_call_ctors?.();
    const version = this.wasm.spike_abi_version();
    if (version !== ABI_VERSION) throw new Error(`spikedb.wasm has ABI version ${version}, expected ${ABI_VERSION}`);
  }

  get running(): boolean {
    return this.stopped === null;
  }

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
      if (at === 0) throw new SpikeError("Invalid", "There is not enough memory for this call");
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
      for (let missed; status !== 0 && (missed = this.wasm.spike_parts(0)); ) {
        this.coming = this.addFiles(missed).finally(() => (this.coming = null));
        await this.coming;
        status = run(at, lengths, out);
      }
      if (status !== 0) throw errorOf(status, this.lastError(reserve));
      return new DataView(this.wasm.memory.buffer).getBigUint64(out, true);
    } catch (error) {
      if (error instanceof SpikeError) throw error;
      this.stopped = new SpikeError("Trap", `The engine stopped on an internal error (${String(error)}); connect again`);
      this.fs.closeAll();
      throw this.stopped;
    } finally {
      if (this.running) for (const [at, size] of held) this.wasm.blood_free(at, size);
    }
  }

  private async addFiles(missed: number): Promise<void> {
    const wanted = FILES.filter((_, bit) => missed >> bit > 0);
    await Promise.all(wanted.map((name) => this.files[name]().catch(() => {})));
    for (const [bit, name] of wanted.entries()) {
      if (this.parts[name]) continue;
      try {
        const module = await this.files[name]();
        const uses = new Set(WebAssembly.Module.imports(module).map((wanted) => wanted.module));
        if (!uses.has(FILES[bit - 1] ?? "core") || FILES.some((file, at) => at >= bit && uses.has(file))) throw new Error("this is another file");
        this.parts[name] = (await WebAssembly.instantiate(module, this.parts)).exports as WebAssembly.ModuleImports;
      } catch (error) {
        throw new SpikeError(
          "Io",
          `This call needs spikedb-${name}.wasm, which could not be loaded (${String(error)}). ` +
            "It belongs beside spikedb.wasm, from the same version; pass it to init() if it is elsewhere",
        );
      }
      this.wasm.spike_parts(1 << bit);
    }
  }

  private lastError(reserve: (size: number) => number): string {
    const length = this.wasm.spike_last_error(0, 0) >>> 0;
    if (length === 0) return "";
    const at = reserve(length);
    this.wasm.spike_last_error(at, length);
    return new TextDecoder().decode(new Uint8Array(this.wasm.memory.buffer, at, length));
  }

  private async bytes(
    inputs: (string | Uint8Array)[],
    run: (at: number[], length: number[], out: number) => number,
  ): Promise<Uint8Array> {
    let copy = new Uint8Array(0);
    await this.call(inputs, (at, length, out) => {
      const status = run(at, length, out);
      if (status !== 0) return status;
      const result = new DataView(this.wasm.memory.buffer).getBigUint64(out, true);
      const data = this.wasm.spike_result_data(result, out) >>> 0;
      const size = Number(new DataView(this.wasm.memory.buffer).getBigUint64(out, true));
      copy = new Uint8Array(this.wasm.memory.buffer, data, size).slice();
      return this.wasm.spike_result_free(result);
    });
    return copy;
  }

  private async change<T>(
    table: bigint,
    make: (then: (status: number, out: number) => number) => Promise<T>,
  ): Promise<{ answer: T; version: number }> {
    let version = 0;
    const answer = await make((status, out) => {
      if (status !== 0 || (status = this.wasm.spike_table_version(table, out + 8)) !== 0) return status;
      version = Number(new DataView(this.wasm.memory.buffer).getBigUint64(out + 8, true));
      return 0;
    });
    return { answer, version };
  }

  resolve(uri: string): string {
    if (uri.startsWith("s3://")) {
      throw new SpikeError("Unsupported", "S3 storage is not supported on WebAssembly");
    }
    if (uri.startsWith("file://")) return normal(uri.slice(7));
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(uri)) {
      throw new SpikeError("Unsupported", `SpikeDB opens a directory in its own storage, not ${uri}`);
    }
    return normal(uri);
  }

  connect(path: string): Promise<bigint> {
    return this.call([path], ([p], [n], out) => this.wasm.spike_connect(p!, n!, out));
  }
  async disconnect(db: bigint): Promise<void> {
    await this.call([], () => this.wasm.spike_disconnect(db));
  }
  async tableNames(db: bigint): Promise<string[]> {
    const json = await this.bytes([], (_at, _n, out) => this.wasm.spike_table_names(db, out));
    return JSON.parse(new TextDecoder().decode(json));
  }
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.call([name, arrow], (at, n, out) => this.wasm.spike_create_table(db, at[0]!, n[0]!, at[1]!, n[1]!, out));
  }
  replaceTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint> {
    return this.call([name, arrow], (at, n, out) => this.wasm.spike_replace_table(db, at[0]!, n[0]!, at[1]!, n[1]!, out));
  }
  openTable(db: bigint, name: string): Promise<bigint> {
    return this.call([name], ([p], [n], out) => this.wasm.spike_open_table(db, p!, n!, out));
  }
  async dropTable(db: bigint, name: string): Promise<void> {
    await this.call([name], ([p], [n]) => this.wasm.spike_drop_table(db, p!, n!));
  }
  async closeTable(table: bigint): Promise<void> {
    if (this.running) await this.call([], () => this.wasm.spike_table_close(table));
  }
  schema(table: bigint): Promise<Uint8Array> {
    return this.bytes([], (_at, _n, out) => this.wasm.spike_table_schema(table, out));
  }
  async add(table: bigint, arrow: Uint8Array): Promise<number> {
    return (await this.change(table, (then) =>
      this.call([arrow], ([p], [n], out) => then(this.wasm.spike_table_add(table, p!, n!), out)))).version;
  }
  async delete(table: bigint, where: string): Promise<{ deleted: number; version: number }> {
    const { answer, version } = await this.change(table, (then) =>
      this.call([where], ([p], [n], out) => then(this.wasm.spike_table_delete(table, p!, n!, out), out)));
    return { deleted: Number(answer), version };
  }
  async update(table: bigint, options: string, arrow: Uint8Array): Promise<Changes> {
    const { answer, version } = await this.change(table, (then) =>
      this.bytes([options, arrow], (at, n, out) =>
        then(this.wasm.spike_table_update(table, at[0]!, n[0]!, at[1]!, n[1]!, out), out)));
    return { ...JSON.parse(new TextDecoder().decode(answer)), version };
  }
  async merge(table: bigint, options: string, arrow: Uint8Array): Promise<Changes> {
    const { answer, version } = await this.change(table, (then) =>
      this.bytes([options, arrow], (at, n, out) =>
        then(this.wasm.spike_table_merge(table, at[0]!, n[0]!, at[1]!, n[1]!, out), out)));
    return { ...JSON.parse(new TextDecoder().decode(answer)), version };
  }
  async changeColumns(table: bigint, options: string, arrow: Uint8Array): Promise<number> {
    return (await this.change(table, (then) =>
      this.call([options, arrow], (at, n, out) =>
        then(this.wasm.spike_table_change_columns(table, at[0]!, n[0]!, at[1]!, n[1]!), out)))).version;
  }
  async count(table: bigint, where: string): Promise<number> {
    return Number(await this.call([where], ([p], [n], out) => this.wasm.spike_table_count(table, p!, n!, out)));
  }
  async optimize(table: bigint): Promise<void> {
    await this.call([], () => this.wasm.spike_table_optimize(table));
  }
  async version(table: bigint): Promise<number> {
    return Number(await this.call([], (_at, _n, out) => this.wasm.spike_table_version(table, out)));
  }
  async verify(table: bigint): Promise<void> {
    await this.call([], () => this.wasm.spike_table_verify(table));
  }
  async createIndex(table: bigint, options: string): Promise<void> {
    await this.call([options], ([p], [n]) => this.wasm.spike_table_create_index(table, p!, n!));
  }
  async indexStats(table: bigint, name: string): Promise<string> {
    return new TextDecoder().decode(await this.bytes([name], ([p], [n], out) => this.wasm.spike_table_index_stats(table, p!, n!, out)));
  }
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array> {
    if (!vector) return this.bytes([query], ([p], [n], out) => this.wasm.spike_table_search(table, p!, n!, out));
    const raw = new Uint8Array(vector.buffer, vector.byteOffset, vector.byteLength);
    return this.bytes([query, raw], (at, n, out) =>
      this.wasm.spike_table_search_vector(table, at[0]!, n[0]!, at[1]!, vector.length, out));
  }
}
