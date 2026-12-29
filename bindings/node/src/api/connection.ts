import type { Table as ArrowTable } from "apache-arrow";
import { type Data, newTable, noRows, type SchemaLike } from "./data.js";
import type { Driver } from "./driver.js";
import { ArteryError } from "./errors.js";
import { encode, type Rows } from "./ipc.js";
import { type EmbedHook, Shared, Table } from "./table.js";

export interface CreateTableOptions {
  mode: "create" | "overwrite" | "exist_ok";
  existOk: boolean;
  schema?: SchemaLike;
}

export interface TableNamesOptions {
  startAfter?: string;
  limit?: number;
}

const opened = new WeakMap<Driver, Map<string, Promise<Shared>>>();

const replacing = new Map<string, Promise<unknown>>();

export interface ConnectOptions {
  verifyOnOpen?: boolean;
  storageOptions?: Record<string, string>;
}

export async function connectWith(
  driver: Driver,
  uri: string,
  setUp?: (db: bigint) => Promise<void>,
  embed?: EmbedHook,
  options: ConnectOptions = {},
): Promise<Connection> {
  const path = driver.resolve(uri);
  const db = await driver.connect(path, options.storageOptions);
  try {
    if (options.verifyOnOpen) await driver.setVerifyOnOpen?.(db, true);
    await setUp?.(db);
  } catch (err) {
    await driver.disconnect(db).catch(() => {});
    throw err;
  }
  return new Connection(driver, path, db, embed);
}

/** A directory of tables. */
export class Connection implements AsyncDisposable {
  private isClosed = false;

  constructor(
    private readonly driver: Driver,
    private readonly path: string,
    private readonly handle: bigint,
    private readonly embed?: EmbedHook,
  ) {
    if (!opened.has(driver)) opened.set(driver, new Map());
  }

  isOpen(): boolean {
    return !this.isClosed;
  }

  async close(): Promise<void> {
    if (this.isClosed) return;
    this.isClosed = true;
    await this.driver.disconnect(this.handle);
  }

  [Symbol.asyncDispose](): Promise<void> {
    return this.close();
  }

  display(): string {
    return `Connection(${this.path})`;
  }

  async tableNames(options: TableNamesOptions = {}): Promise<string[]> {
    const { startAfter, limit } = options;
    if (limit !== undefined && (!Number.isSafeInteger(limit) || limit < 0)) {
      throw new ArteryError("Invalid", "limit");
    }
    const names = (await this.driver.tableNames(this.live())).sort();
    const after = startAfter === undefined ? names : names.filter((name) => name > startAfter);
    return after.slice(0, limit);
  }

  async openTable(name: string): Promise<Table> {
    const db = this.live();
    return this.share(name, () => this.driver.openTable(db, name));
  }

  async createTable(name: string, data: Data, options?: Partial<CreateTableOptions>): Promise<Table>;
  async createTable(options: { name: string; data: Data } & Partial<CreateTableOptions>): Promise<Table>;
  async createTable(
    first: string | ({ name: string; data: Data } & Partial<CreateTableOptions>),
    data?: Record<string, unknown>[] | ArrowTable,
    options?: Partial<CreateTableOptions>,
  ): Promise<Table> {
    const [name, input, opts] = typeof first === "string" ? [first, data ?? [], options] : [first.name, first.data, first];
    return this.create(name, async () => {
      const schema = opts?.schema ?? (Array.isArray((input as ArrowTable | undefined)?.schema?.fields) ? (input as ArrowTable).schema : undefined);
      const filled = this.embed && schema ? await this.embed.fill(input, noRows(schema).fields) : input;
      return newTable(filled, opts?.schema);
    }, opts);
  }

  async createEmptyTable(name: string, schema: SchemaLike, options?: Partial<CreateTableOptions>): Promise<Table> {
    return this.create(name, async () => noRows(schema), options);
  }

  async dropTable(name: string): Promise<void> {
    const db = this.live();
    await this.closeShared(name);
    await this.driver.dropTable(db, name);
  }

  async dropAllTables(): Promise<void> {
    for (const name of await this.tableNames()) await this.dropTable(name);
  }

  private async create(name: string, make: () => Promise<Rows>, options: Partial<CreateTableOptions> = {}): Promise<Table> {
    const db = this.live();
    const mode = options.mode ?? (options.existOk ? "exist_ok" : "create");
    if (!["create", "overwrite", "exist_ok"].includes(mode)) {
      throw new ArteryError("Invalid", `mode must be create, overwrite or exist_ok, not ${mode}`);
    }
    if (mode === "overwrite") return this.replace(db, name, encode(await make()));
    const exists = (await this.driver.tableNames(db)).includes(name);
    if (exists && mode === "create") throw new ArteryError("Exists", `Table '${name}' already exists`);
    if (exists && mode === "exist_ok") return this.openTable(name);
    const arrow = encode(await make());
    return this.share(name, () => this.driver.createTable(db, name, arrow));
  }

  private replace(db: bigint, name: string, arrow: Uint8Array): Promise<Table> {
    const key = this.key(name);
    const table = (replacing.get(key) ?? Promise.resolve()).then(() => this.replaceNow(db, name, arrow));
    const done: Promise<void> = table.then(() => {}, () => {}).then(() => {
      if (replacing.get(key) === done) replacing.delete(key);
    });
    replacing.set(key, done);
    return table;
  }

  private async replaceNow(db: bigint, name: string, arrow: Uint8Array): Promise<Table> {
    const made = await this.driver.replaceTable(db, name, arrow).catch(async (error) => {
      if (error?.["kind"] !== "Locked") throw error;
      await this.closeShared(name);
      return this.driver.replaceTable(db, name, arrow);
    });
    let used = false;
    const table = await this.share(name, async () => {
      used = true;
      return made;
    });
    if (!used) {
      await this.driver.closeTable(made);
      await table.reload();
    }
    return table;
  }

  private get tables(): Map<string, Promise<Shared>> {
    return opened.get(this.driver)!;
  }

  private key(name: string): string {
    return `${this.path}\0${name}`;
  }

  private async share(name: string, open: () => Promise<bigint>): Promise<Table> {
    const key = this.key(name);
    const wrap = (shared: Shared): Table => new Table(name, this.driver, shared, (arrow) => this.replace(this.live(), name, arrow), this.embed);
    for (;;) {
      const current = this.tables.get(key);
      if (!current) break;
      const shared = await current.catch(() => null);
      if (shared?.open) return wrap(shared);
      await shared?.close().catch(() => {});
      if (this.tables.get(key) === current) this.tables.delete(key);
    }
    const opening: Promise<Shared> = open().then(async (handle) => {
      const shared = new Shared(this.driver, handle, () => {
        if (this.tables.get(key) === opening) this.tables.delete(key);
      });
      try {
        return await shared.load();
      } catch (error) {
        await shared.close().catch(() => {});
        throw error;
      }
    });
    this.tables.set(key, opening);
    try {
      return wrap(await opening);
    } catch (error) {
      if (this.tables.get(key) === opening) this.tables.delete(key);
      throw error;
    }
  }

  private async closeShared(name: string): Promise<void> {
    const shared = await this.tables.get(this.key(name))?.catch(() => null);
    await shared?.close();
  }

  private live(): bigint {
    if (this.isClosed) throw new ArteryError("Closed", "Connection is closed");
    return this.handle;
  }
}
