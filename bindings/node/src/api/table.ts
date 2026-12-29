import type { DataType, Field, Schema, Table as ArrowTable } from "apache-arrow";
import { type Data, moreRows, noRows, someRows, toArrow } from "./data.js";
import type { Driver } from "./driver.js";
import { ArteryError } from "./errors.js";
import { FullTextQuery } from "./fulltext.js";
import type { IndexOptions } from "./indices.js";
import { type ColumnField, decode, encode, type Kind } from "./ipc.js";
import { MergeInsertBuilder } from "./merge.js";
import { type IntoVector, Query, type VectorQuery } from "./query.js";
import type { History, OptimizeOptions, Tags, Version, WriteResult } from "./versions.js";

/**
 * An open table, shared by every `Table` for it. The engine lets one writer open a table, while
 * programs written for LanceDB open the same one freely.
 * @internal
 */
export class Shared {
  private users = 0;
  private closing: Promise<void> | null = null;
  private readonly old = new Set<Shared>();
  fields!: ColumnField[];

  constructor(
    private readonly driver: Driver,
    readonly handle: bigint,
    private readonly forget: () => void,
  ) {}

  async load(): Promise<this> {
    this.fields = decode(await this.driver.schema(this.handle)).fields;
    return this;
  }

  get open(): boolean {
    return this.closing === null;
  }

  async withOld(handle: bigint): Promise<Shared> {
    const shared: Shared = new Shared(this.driver, handle, () => this.old.delete(shared));
    this.old.add(shared);
    return shared.load();
  }

  use(): void {
    this.users++;
  }

  release(): Promise<void> {
    this.users--;
    return this.users <= 0 ? this.close() : Promise.resolve();
  }

  close(): Promise<void> {
    if (!this.closing) {
      const old = [...this.old].map((version) => version.close());
      this.closing = Promise.all([...old, this.driver.closeTable(this.handle)]).then(() => {});
      const done = (): void => this.forget();
      this.closing.then(done, done);
    }
    return this.closing;
  }
}

/**
 * What `Table.update` sets, and where: plain values, or SQL expressions, which see each row as it was. Without
 * `where` it changes every row.
 */
export type UpdateOptions = { where?: string } & (
  | { values: Map<string, unknown> | Record<string, unknown>; valuesSql?: undefined }
  | { valuesSql: Map<string, string> | Record<string, string>; values?: undefined }
);

export interface UpdateResult extends WriteResult {
  rowsUpdated: number;
}

/** A column for `addColumns`, worked out from the others by a SQL expression. */
export interface AddColumnsSql {
  name: string;
  valueSql: string;
}

/** A change to one column for `alterColumns`. `path` names it, with dots for a field of a struct. */
export interface ColumnAlteration {
  path: string;
  rename?: string;
  nullable?: boolean;
  dataType?: DataType;
}

/** Statistics returned by `Table.indexStats`. */
export interface IndexStatistics {
  numIndexedRows: number;
  numUnindexedRows: number;
  indexType: string;
  distanceType: string | null;
  numIndices: number;
}

/** @internal */
export interface EmbedHook {
  fill(data: Data, fields: ColumnField[]): Data | Promise<Data>;
  query(text: string, fields: ColumnField[]): { column: string; vector: Promise<Float32Array> } | null;
}

const dropped = new FinalizationRegistry<Shared>((shared) => {
  shared.release().catch(() => {});
});

function letGo(old: Shared): Promise<void> {
  dropped.unregister(old);
  return old.release();
}

function sameFields(a: ColumnField[], b: ColumnField[]): boolean {
  const text = (fields: ColumnField[]): string => JSON.stringify(fields.map((f) => [f.name, f.kind, f.nullable, ...f.metadata]));
  return text(a) === text(b);
}

const unindexed = (k: Kind): boolean =>
  k.type === "list"
    ? k.sorted !== undefined || /float|list|vector/.test(k.item.kind.type) || unindexed(k.item.kind)
    : k.type === "int" ? k.bits === 64 && !k.signed : /bytes|fixed|decimal|null|struct/.test(k.type);

interface ArrowShape {
  typeId?: number;
  precision?: number;
  bitWidth?: number;
  isSigned?: boolean;
  children?: { type?: ArrowShape }[] | null;
}

function vectorEncoding(type: DataType): string | null {
  const shape = type as unknown as ArrowShape;
  const item = shape.children?.[0]?.type;
  if (shape.typeId !== 16 || !item) return null;
  return item.typeId === 3 ? (item.precision === 0 ? "f16" : item.precision === 1 ? "f32" : null)
    : item.typeId === 2 && item.bitWidth === 8 && !item.isSigned ? "u8" : null;
}

export class Table implements AsyncDisposable {
  private isClosed = false;
  private old: Shared | null = null;

  constructor(
    readonly name: string,
    private readonly driver: Driver,
    private shared: Shared,
    private readonly overwrite?: (arrow: Uint8Array) => Promise<Table>,
    private readonly embed?: EmbedHook,
  ) {
    shared.use();
    dropped.register(this, shared, this);
  }

  isOpen(): boolean {
    return !this.isClosed && this.shared.open;
  }

  async close(): Promise<void> {
    if (this.isClosed) return;
    this.isClosed = true;
    dropped.unregister(this);
    await Promise.all([this.checkoutLatest(), this.shared.release()]);
  }

  [Symbol.asyncDispose](): Promise<void> {
    return this.close();
  }

  display(): string {
    return `Table(${this.name})`;
  }

  async schema(): Promise<Schema> {
    const { fields } = await this.reload();
    return (await toArrow({ fields, batches: [] }, fields.map(({ name }, from) => ({ from, name })))).schema;
  }

  async add(data: Data, options?: { mode?: "append" | "overwrite" }): Promise<WriteResult & { numRows: number }> {
    const { handle } = this.live();
    const mode = options?.mode ?? "append";
    if (!["append", "overwrite"].includes(mode)) throw new ArteryError("Invalid", `mode: ${mode}`);
    if (mode === "overwrite" && !this.overwrite) throw new ArteryError("Invalid", "overwrite is not supported on a branch");
    if (mode === "overwrite" && this.old) throw new ArteryError("Invalid", "checked out");
    return this.withFields((fields) => {
      const go = async (ready: Data) => {
        const rows = moreRows(ready, fields);
        const numRows = rows.batches.reduce((n, b) => n + b.rows, 0);
        if (mode === "append") {
          if (!numRows) throw new ArteryError("Invalid", "No rows");
          return { version: await this.driver.add(handle, encode(rows)), numRows };
        }
        const next = await this.overwrite!(encode(rows));
        const version = await next.version();
        if (next.shared !== this.shared) {
          dropped.unregister(this);
          (this.shared = next.shared).use();
          dropped.register(this, this.shared, this);
        }
        await next.close();
        return { version, numRows };
      };
      const filled = this.embed?.fill(data, fields) ?? data;
      return filled instanceof Promise ? filled.then(go) : go(filled);
    });
  }

  private async withFields<T>(send: (fields: ColumnField[]) => Promise<T>): Promise<T> {
    const { fields } = this.live();
    try {
      return await send(fields);
    } catch (error) {
      const now = await this.reload().catch(() => null);
      if (!now || sameFields(now.fields, fields)) throw error;
      return send(now.fields);
    }
  }

  async reload(): Promise<Shared> {
    return this.live().load();
  }

  async countRows(filter = ""): Promise<number> {
    return this.driver.count(this.live().handle, filter);
  }

  async delete(predicate: string): Promise<WriteResult & { numDeletedRows: number }> {
    const { handle } = this.live();
    if (typeof predicate !== "string" || predicate.trim() === "") throw new ArteryError("Invalid", "Empty filter");
    const { deleted, version } = await this.driver.delete(handle, predicate);
    return { version, numDeletedRows: deleted };
  }

  update(options: UpdateOptions): Promise<UpdateResult>;
  update(valuesSql: Map<string, string> | Record<string, string>, options?: { where?: string }): Promise<UpdateResult>;
  async update(first: UpdateOptions | Map<string, string> | Record<string, string>, second?: { where?: string }): Promise<UpdateResult> {
    const { handle } = this.live();
    if (typeof first !== "object" || first === null) throw new ArteryError("Invalid", "Bad update");
    const named = !(first instanceof Map) && [first.values, first.valuesSql].some((v) => typeof v === "object");
    const { values, valuesSql, where } = (named ? first : { valuesSql: first, ...second }) as { [key: string]: unknown };
    if (values && valuesSql) throw new ArteryError("Invalid", "values or valuesSql");
    const given = values ?? valuesSql;
    const sets = given instanceof Map ? Object.fromEntries(given) : { ...(given as object) };
    if (Object.keys(sets).length === 0) throw new ArteryError("Invalid", "Empty update");
    const { updated, version } = values
      ? await this.withFields((fields) => this.driver.update(handle, JSON.stringify({ where }), encode(someRows([sets], fields))))
      : await this.driver.update(handle, JSON.stringify({ where, set: sets }), new Uint8Array(0));
    return { version, rowsUpdated: updated };
  }

  mergeInsert(on: string | string[]): MergeInsertBuilder {
    return new MergeInsertBuilder(typeof on === "string" ? [on] : [...on], async (options, data) => {
      const { handle } = this.live();
      return this.withFields((fields) => this.driver.merge(handle, options, encode(someRows(data, fields))));
    });
  }

  async addColumns(columns: AddColumnsSql[] | Field | Field[] | Schema): Promise<WriteResult> {
    const given = Array.isArray(columns) ? columns : "fields" in columns ? columns.fields : [columns];
    const sql = given.filter((c): c is AddColumnsSql => "valueSql" in c);
    if (sql.length === 0) return this.changeColumns("", { fields: given } as Schema);
    if (sql.length < given.length) throw new ArteryError("Invalid", "Mixed columns");
    const add = Object.fromEntries(sql.map((c) => [c.name, c.valueSql]));
    if (Object.keys(add).length < sql.length) throw new ArteryError("Invalid", "Duplicate column");
    return this.changeColumns({ add });
  }

  async alterColumns(alterations: ColumnAlteration[]): Promise<WriteResult> {
    const current = new Map((await this.reload()).fields.map((field) => [field.name, field]));
    const types: { name: string; type: DataType; nullable: boolean; metadata: Map<string, string> }[] = [];
    const alter = alterations.map(({ path, rename, nullable, dataType }, i) => {
      if (!dataType) return { path, rename, nullable };
      if (typeof dataType !== "object") throw new ArteryError("Unsupported", "Need Arrow type");
      const previous = current.get(path);
      const encoding = vectorEncoding(dataType);
      const metadata = new Map([...(previous?.metadata ?? [])].filter(([key]) => key.startsWith("artery.")));
      if (encoding !== null) metadata.set("artery.encoding", encoding);
      types.push({ name: String(i), type: dataType, nullable: true, metadata });
      return { path, rename, nullable, type: String(i) };
    });
    return this.changeColumns({ alter }, types.length > 0 ? ({ fields: types } as unknown as Schema) : undefined);
  }

  async dropColumns(columnNames: string[]): Promise<WriteResult> {
    return this.changeColumns({ drop: columnNames });
  }

  private async changeColumns(options: object | "", schema?: Schema): Promise<WriteResult> {
    const { handle } = this.live();
    const arrow = schema ? encode(noRows(schema)) : new Uint8Array(0);
    const version = await this.driver.changeColumns(handle, options && JSON.stringify(options), arrow);
    await this.reload();
    return { version };
  }

  async version(): Promise<number> {
    return this.driver.version(this.live().handle);
  }

  currentBranch(): string | null {
    return null;
  }

  async branches(): Promise<Branches> {
    throw new ArteryError("Unsupported", "");
  }

  async listVersions(): Promise<Version[]> {
    return this.history().list(this.shared.handle);
  }

  async checkout(version: number | string): Promise<void> {
    const old = await this.shared.withOld(await this.history().open(this.shared.handle, version));
    if (this.isClosed) return old.close();
    const before = this.old;
    this.old = old;
    old.use();
    dropped.register(this, old, old);
    if (before) await letGo(before);
  }

  async checkoutLatest(): Promise<void> {
    const { old } = this;
    this.old = null;
    if (old) await letGo(old);
  }

  async restore(version?: number | string): Promise<void> {
    await this.history().restore(this.shared.handle, version, this.live().handle);
    await this.checkoutLatest();
    await this.reload();
  }

  async tags(): Promise<Tags> {
    return this.history().tags(() => ({ shown: this.live().handle, latest: this.shared.handle }));
  }

  private history(): History {
    this.live();
    if (!this.driver.history) throw new ArteryError("Unsupported", "No history");
    return this.driver.history;
  }

  query(): Query {
    return new Query({ search: async (query, vector) => this.driver.search(this.live().handle, query, vector) });
  }

  search(query: string | FullTextQuery, queryType?: "auto" | "fts", ftsColumns?: string | string[]): Query;
  search(query: string, queryType: "vector" | "hybrid", ftsColumns?: string | string[]): VectorQuery;
  search(query: IntoVector, queryType?: "auto" | "vector"): VectorQuery;
  search(query: string | FullTextQuery | IntoVector, queryType = "auto", ftsColumns?: string | string[]): Query | VectorQuery {
    if (typeof query !== "string" && !(query instanceof FullTextQuery)) {
      if (queryType === "fts") throw new ArteryError("Invalid", "Vector query with fts");
      return this.vectorSearch(query);
    }
    if (queryType !== "fts" && typeof query === "string") {
      const emb = this.embed?.query(query, this.live().fields);
      if (emb) {
        const base = queryType === "hybrid" ? this.query().fullTextSearch(query, { columns: ftsColumns }) : this.query();
        return base.nearestTo(emb.vector).column(emb.column);
      }
    }
    if (queryType !== "auto" && queryType !== "fts") throw new ArteryError("Unsupported", "No embedding");
    return this.query().fullTextSearch(query, { columns: ftsColumns });
  }

  vectorSearch(vector: IntoVector): VectorQuery {
    return this.query().nearestTo(vector);
  }

  async createIndex(column: string, options?: Partial<IndexOptions>): Promise<void> {
    const { fields, handle } = await this.reload();
    const field = fields.find((f) => f.name === column);
    if (!field) throw new ArteryError("NotFound", `No column '${column}'`);
    if (field.kind.type === "vector") {
      const { metric, encoding, filterColumn } = options?.config ?? {};
      await this.driver.createIndex(handle, JSON.stringify({ column, metric, encoding, filter_column: filterColumn }));
      await this.shared.load();
    } else if (field.kind.type === "text") {
      const text = options?.config?.text;
      if (text) await this.driver.createIndex(handle, JSON.stringify({ column, text }));
      else await this.driver.optimize(handle);
    } else {
      await this.driver.optimize(handle);
    }
  }

  async listIndices(): Promise<{ name: string; indexType: string; columns: string[] }[]> {
    const { fields } = await this.reload();
    return fields.filter((f) => !unindexed(f.kind)).map(({ name, kind: k }) => ({
      name: `${name}_idx`,
      indexType: k.type === "vector" ? "Graph" : k.type === "text" ? "FTS" : k.type === "list" ? "LabelList" : "BTree",
      columns: [name],
    }));
  }

  async indexStats(name: string): Promise<IndexStatistics | null> {
    const { handle } = this.live();
    if (!this.driver.indexStats) throw new ArteryError("Unsupported", "No indexStats");
    const s = JSON.parse(await this.driver.indexStats(handle, name));
    return s.found ? {
      numIndexedRows: s.num_indexed_rows,
      numUnindexedRows: s.num_unindexed_rows,
      indexType: s.index_type,
      distanceType: s.distance_type,
      numIndices: s.num_indices,
    } : null;
  }

  async waitForIndex(): Promise<void> {}

  async optimize(options: Partial<OptimizeOptions> = {}): Promise<void> {
    const { handle } = this.live();
    const { cleanupOlderThan } = options;
    const { history } = this.driver;
    return cleanupOlderThan && history ? history.optimize(handle, cleanupOlderThan) : this.driver.optimize(handle);
  }

  async verify(): Promise<void> {
    await this.driver.verify(this.live().handle);
  }

  async toArrow(): Promise<ArrowTable> {
    return this.query().toArrow();
  }

  private live(): Shared {
    if (!this.isOpen()) throw new ArteryError("Closed", `Table ${this.name} is closed`);
    return this.old ?? this.shared;
  }
}


/** What a branch fork records. */
export interface BranchMetadata {
  parentBranch?: string;
  parentVersion: number;
  manifestSize: number;
}

export interface CreateBranchOptions {
  fromTag: string;
  fromRef?: string;
  fromVersion?: number;
}

export interface BranchDiff {
  branch: string;
  parentBranch: string | null;
  baseVersion: number;
  branchVersion: number;
  mainVersion: number;
  schemaChanged: boolean;
  rowsAdded: number;
  rowsDeleted: number;
  conflict: boolean;
  reason: string | null;
}

export interface CherryPickResult {
  status: "applied" | "dry_run" | "failed" | string;
  reason: string | null;
  branch: string;
  parentBranch: string | null;
  baseVersion: number;
  branchVersion: number;
  mainVersion: number;
  version: number;
  schemaChanged: boolean;
  rowsAdded: number;
  rowsDeleted: number;
  rowsUpdated: number;
  conflict: boolean;
}

/** Branch manager for a {@link Table}. Node replaces its methods with the full implementation; \
 * other engines have none and fail `Unsupported`. */
export interface Branches {
  list(): Promise<Record<string, BranchMetadata>>;
  create(name: string, options: CreateBranchOptions): Promise<Table>;
  create(name: string, fromRef?: string, fromVersion?: number): Promise<Table>;
  checkout(name: string, version?: number): Promise<Table>;
  delete(name: string): Promise<void>;
  diff(fromBranch: string): Promise<BranchDiff>;
  cherryPick(fromBranch: string, dryRun?: boolean): Promise<CherryPickResult>;
}

export class Branches {
  constructor() {}
}
