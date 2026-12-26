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
  /** Old versions of this table that are open. They close with it. */
  private readonly old = new Set<Shared>();
  fields!: ColumnField[];

  constructor(
    private readonly driver: Driver,
    readonly handle: bigint,
    private readonly forget: () => void,
    readonly branch: string | null = null,
  ) {}

  async load(): Promise<this> {
    this.fields = decode(await this.driver.schema(this.handle)).fields;
    return this;
  }

  get open(): boolean {
    return this.closing === null;
  }

  /** Takes the handle of an old version, for the one `Table` that checks it out. */
  async withOld(handle: bigint): Promise<Shared> {
    const shared: Shared = new Shared(this.driver, handle, () => this.old.delete(shared), this.branch);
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
  /** Another type of the same kind, such as `Int32` for an `Int64`, or `Float16` items for a vector. */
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

/** Closes a table whose last `Table` was dropped without `close`. */
const dropped = new FinalizationRegistry<Shared>((shared) => {
  shared.release().catch(() => {});
});

/** Closes an old version that its table no longer shows. */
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

export class Table implements AsyncDisposable {
  private isClosed = false;
  /** The version checked out, if any. */
  private old: Shared | null = null;

  /** @internal */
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

  /** Releases the table. LanceDB returns nothing here; awaiting this one waits for the files to close. */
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

  /** The table's columns, as an Arrow schema. Needs the `apache-arrow` package. */
  async schema(): Promise<Schema> {
    const { fields } = await this.reload();
    return (await toArrow({ fields, batches: [] }, fields.map(({ name }, from) => ({ from, name })))).schema;
  }

  /** Adds rows, or replaces every row with `mode: "overwrite"`. They are on disk, and searchable, when this resolves. */
  async add(data: Data, options?: { mode?: "append" | "overwrite" }): Promise<WriteResult & { numRows: number }> {
    const { handle } = this.live();
    const mode = options?.mode ?? "append";
    if (!["append", "overwrite"].includes(mode)) throw new ArteryError("Invalid", `mode: ${mode}`);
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

  /** Sends rows made for the table's columns, and again if those turn out to have changed. */
  private async withFields<T>(send: (fields: ColumnField[]) => Promise<T>): Promise<T> {
    const { fields } = this.live();
    try {
      return await send(fields);
    } catch (error) {
      // Another process may have replaced the table by one with other columns.
      const now = await this.reload().catch(() => null);
      if (!now || sameFields(now.fields, fields)) throw error;
      return send(now.fields);
    }
  }

  /**
   * Reads the columns again.
   * @internal
   */
  async reload(): Promise<Shared> {
    return this.live().load();
  }

  /** How many rows there are, or how many match a `where` expression. */
  async countRows(filter = ""): Promise<number> {
    return this.driver.count(this.live().handle, filter);
  }

  /** Deletes the rows matching a `where` expression. */
  async delete(predicate: string): Promise<WriteResult & { numDeletedRows: number }> {
    const { handle } = this.live();
    if (typeof predicate !== "string" || predicate.trim() === "") throw new ArteryError("Invalid", "Empty filter");
    const { deleted, version } = await this.driver.delete(handle, predicate);
    return { version, numDeletedRows: deleted };
  }

  /**
   * Sets columns of the rows matching `where`, all in one step. The rows move to the end of the table, and
   * searches scan them until the next `optimize`.
   */
  update(options: UpdateOptions): Promise<UpdateResult>;
  /** The same as `update({ valuesSql, where })`. */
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

  /**
   * Updates, adds and deletes rows by comparing new ones to the table on the columns `on`. To replace rows
   * that exist and add the others:
   * `table.mergeInsert("id").whenMatchedUpdateAll().whenNotMatchedInsertAll().execute(rows)`.
   */
  mergeInsert(on: string | string[]): MergeInsertBuilder {
    return new MergeInsertBuilder(typeof on === "string" ? [on] : [...on], async (options, data) => {
      const { handle } = this.live();
      return this.withFields((fields) => this.driver.merge(handle, options, encode(someRows(data, fields))));
    });
  }

  /**
   * Adds columns: made by expressions from the ones there are, or as Arrow fields, which start out null in
   * every row. Stored rows are not written again.
   */
  async addColumns(columns: AddColumnsSql[] | Field | Field[] | Schema): Promise<WriteResult> {
    const given = Array.isArray(columns) ? columns : "fields" in columns ? columns.fields : [columns];
    const sql = given.filter((c): c is AddColumnsSql => "valueSql" in c);
    if (sql.length === 0) return this.changeColumns("", { fields: given } as Schema);
    if (sql.length < given.length) throw new ArteryError("Invalid", "Mixed columns");
    const add = Object.fromEntries(sql.map((c) => [c.name, c.valueSql]));
    if (Object.keys(add).length < sql.length) throw new ArteryError("Invalid", "Duplicate column");
    return this.changeColumns({ add });
  }

  /** Renames columns, changes their type to another of the same kind, or whether they may hold nulls. */
  async alterColumns(alterations: ColumnAlteration[]): Promise<WriteResult> {
    const types: { name: string; type: DataType; nullable: boolean; metadata: Map<string, string> }[] = [];
    const alter = alterations.map(({ path, rename, nullable, dataType }, i) => {
      if (!dataType) return { path, rename, nullable };
      if (typeof dataType !== "object") throw new ArteryError("Unsupported", "Need Arrow type");
      const [items] = (dataType.children ?? []) as { type: { typeId: number; precision?: number } }[];
      const half = items?.type.typeId === 3 && items.type.precision === 0;
      types.push({ name: String(i), type: dataType, nullable: true, metadata: new Map(half ? [["artery.encoding", "f16"]] : []) });
      return { path, rename, nullable, type: String(i) };
    });
    return this.changeColumns({ alter }, types.length > 0 ? ({ fields: types } as unknown as Schema) : undefined);
  }

  /** Drops columns. `struct.field` drops a part of a struct. `optimize` frees their space once it is worth it. */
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

  /** The version that the table shows. */
  async version(): Promise<number> {
    return this.driver.version(this.live().handle);
  }

  /** The branch this handle is scoped to, or `null` for `main`. */
  currentBranch(): string | null {
    this.live();
    return this.shared.branch;
  }

  /** Branches of this table: `const branches = await table.branches(); await branches.create("dev")`. */
  async branches(): Promise<Branches> {
    this.live();
    if (!this.driver.branches) throw new ArteryError("Unsupported", "Branches are not supported by this engine");
    return new Branches(this);
  }

  /** @internal */
  branchDriver(): Driver {
    return this.driver;
  }

  /** @internal */
  branchHandle(): bigint {
    return this.shared.handle;
  }

  /** @internal */
  async wrapBranch(branch: string | null, handle: bigint): Promise<Table> {
    const shared = new Shared(this.driver, handle, () => {}, branch);
    try {
      await shared.load();
    } catch (error) {
      await shared.close().catch(() => {});
      throw error;
    }
    return new Table(this.name, this.driver, shared, undefined, this.embed);
  }

  /** Every version there still is, oldest first. */
  async listVersions(): Promise<Version[]> {
    return this.history().list(this.shared.handle);
  }

  /**
   * Shows the table as it was at a version, given by number or tag. It cannot be changed meanwhile. This is
   * about this `Table` alone, and `checkoutLatest` goes back to the present.
   */
  async checkout(version: number | string): Promise<void> {
    const old = await this.shared.withOld(await this.history().open(this.shared.handle, version));
    if (this.isClosed) return old.close();
    const before = this.old;
    this.old = old;
    old.use();
    dropped.register(this, old, old);
    if (before) await letGo(before);
  }

  /** Shows the newest version again, and each one after it. */
  async checkoutLatest(): Promise<void> {
    const { old } = this;
    this.old = null;
    if (old) await letGo(old);
  }

  /** Makes the table what it was at `version`, or at the version checked out, as a new version. */
  async restore(version?: number | string): Promise<void> {
    await this.history().restore(this.shared.handle, version, this.live().handle);
    await this.checkoutLatest();
    await this.reload();
  }

  /** Names for versions: `await (await table.tags()).create("before-import")`. */
  async tags(): Promise<Tags> {
    return this.history().tags(() => ({ shown: this.live().handle, latest: this.shared.handle }));
  }

  private history(): History {
    this.live();
    if (!this.driver.history) throw new ArteryError("Unsupported", "No history");
    return this.driver.history;
  }

  /** Every row, until you narrow it. */
  query(): Query {
    return new Query({ search: async (query, vector) => this.driver.search(this.live().handle, query, vector) });
  }

  /** Searches by vector, or by text if `query` is a string or a full-text query. For both: `query().nearestTo(v).fullTextSearch(s)`. */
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

  /**
   * Builds the index for a column, and chooses how a vector column is compared and stored. Searching
   * works without one, by scanning.
   */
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
    }
  }

  /** One entry for each indexed column. */
  async listIndices(): Promise<{ name: string; indexType: string; columns: string[] }[]> {
    const { fields } = await this.reload();
    return fields.filter((f) => !unindexed(f.kind)).map(({ name, kind: k }) => ({
      name: `${name}_idx`,
      indexType: k.type === "vector" ? "Graph" : k.type === "text" ? "FTS" : k.type === "list" ? "LabelList" : "BTree",
      columns: [name],
    }));
  }

  /** Statistics for an index by column or `<column>_idx` name, or `null` if none matches. */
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

  /** Resolves immediately; indexes are ready when created. */
  async waitForIndex(): Promise<void> {}

  /**
   * Indexes rows added since the last time and drops deleted ones. Also removes the versions older than 7
   * days, or made before `cleanupOlderThan`, and the files only they use. The newest and those with a tag stay.
   */
  async optimize(options: Partial<OptimizeOptions> = {}): Promise<void> {
    const { handle } = this.live();
    const { cleanupOlderThan } = options;
    const { history } = this.driver;
    return cleanupOlderThan && history ? history.optimize(handle, cleanupOlderThan) : this.driver.optimize(handle);
  }

  /**
   * Reads the whole table and checks it for damage by the disk, which searches do not: until this or
   * `optimize` runs, they can return damaged rows. Rejects with kind `Corrupt` if there is any.
   * `createIndex` on a vector column repairs damaged indexes; damaged rows have to come from a copy.
   */
  async verify(): Promise<void> {
    await this.driver.verify(this.live().handle);
  }

  /** The whole table. Needs the `apache-arrow` package. */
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
  /** Source branch, omitted for `main`. */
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

/** Branch manager for a {@link Table}. */
export class Branches {
  constructor(private readonly table: Table) {}

  private driver(): Driver {
    const d = this.table.branchDriver();
    if (!d.branches || !d.createBranch || !d.checkoutBranch || !d.deleteBranch || !d.branchDiff || !d.branchCherryPick) {
      throw new ArteryError("Unsupported", "Branches are not supported by this engine");
    }
    return d;
  }

  /** Every branch but main, mapping name to its metadata. */
  async list(): Promise<Record<string, BranchMetadata>> {
    const d = this.driver();
    const raw = await d.branches!(this.table.branchHandle());
    const out: Record<string, BranchMetadata> = {};
    for (const [name, b] of Object.entries(raw)) {
      const meta: BranchMetadata = { parentVersion: b.parent_version, manifestSize: b.manifest_size };
      if (b.parent_branch !== null && b.parent_branch !== undefined) meta.parentBranch = b.parent_branch;
      out[name] = meta;
    }
    return out;
  }

  /** Creates a branch and returns a handle scoped to it. */
  async create(name: string, options: CreateBranchOptions): Promise<Table>;
  async create(name: string, fromRef?: string, fromVersion?: number): Promise<Table>;
  async create(
    name: string,
    fromRefOrOptions?: string | CreateBranchOptions,
    fromVersion?: number,
  ): Promise<Table> {
    let fromRef: string | undefined;
    let version: number | undefined = fromVersion;
    let fromTag: string | undefined;
    if (typeof fromRefOrOptions === "object" && fromRefOrOptions !== null) {
      fromRef = fromRefOrOptions.fromRef;
      version = fromRefOrOptions.fromVersion ?? fromVersion;
      fromTag = fromRefOrOptions.fromTag;
      if (typeof fromTag !== "string") throw new ArteryError("Invalid", "branch source options must include fromTag");
    } else {
      fromRef = fromRefOrOptions;
    }
    if (fromTag !== undefined && (fromRef !== undefined || version !== undefined)) {
      throw new ArteryError("Invalid", "fromTag cannot be combined with fromRef or fromVersion; pass only one source");
    }
    if (fromRef === "main") fromRef = undefined;
    const d = this.driver();
    const options: Record<string, unknown> = { name };
    if (fromRef !== undefined) options.from_ref = fromRef;
    if (version !== undefined) options.from_version = version;
    if (fromTag !== undefined) options.from_tag = fromTag;
    const handle = await d.createBranch!(this.table.branchHandle(), JSON.stringify(options));
    return this.table.wrapBranch(name, handle);
  }

  /** Opens a branch handle, or a pinned read-only handle at `version`. */
  async checkout(name: string, version?: number): Promise<Table> {
    const d = this.driver();
    const options: Record<string, unknown> = { name };
    if (version !== undefined) options.version = version;
    const handle = await d.checkoutBranch!(this.table.branchHandle(), JSON.stringify(options));
    return this.table.wrapBranch(name === "main" ? null : name, handle);
  }

  async delete(name: string): Promise<void> {
    await this.driver().deleteBranch!(this.table.branchHandle(), name);
  }

  /** Compares a branch with its fork point and main. */
  async diff(fromBranch: string): Promise<BranchDiff> {
    const raw = await this.driver().branchDiff!(this.table.branchHandle(), fromBranch);
    return {
      branch: raw.branch as string,
      parentBranch: (raw.parent_branch as string | null) ?? null,
      baseVersion: raw.base_version as number,
      branchVersion: raw.branch_version as number,
      mainVersion: raw.main_version as number,
      schemaChanged: raw.schema_changed as boolean,
      rowsAdded: raw.rows_added as number,
      rowsDeleted: raw.rows_deleted as number,
      conflict: raw.conflict as boolean,
      reason: (raw.reason as string | null) ?? null,
    };
  }

  /** Cherry-picks a branch onto main, or previews it with `dryRun`. */
  async cherryPick(fromBranch: string, dryRun = false): Promise<CherryPickResult> {
    const raw = await this.driver().branchCherryPick!(this.table.branchHandle(), fromBranch, dryRun);
    return {
      status: raw.status as string,
      reason: (raw.reason as string | null) ?? null,
      branch: raw.branch as string,
      parentBranch: (raw.parent_branch as string | null) ?? null,
      baseVersion: raw.base_version as number,
      branchVersion: raw.branch_version as number,
      mainVersion: raw.main_version as number,
      version: raw.version as number,
      schemaChanged: raw.schema_changed as boolean,
      rowsAdded: raw.rows_added as number,
      rowsDeleted: raw.rows_deleted as number,
      rowsUpdated: raw.rows_updated as number,
      conflict: raw.conflict as boolean,
    };
  }
}
