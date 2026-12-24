import type { Schema, Table as ArrowTable } from "apache-arrow";
import { type Data, moreRows, someRows, toArrow } from "./data.js";
import type { Driver } from "./driver.js";
import { ArteryError } from "./errors.js";
import type { IndexOptions } from "./indices.js";
import { type ColumnField, decode, encode } from "./ipc.js";
import { MergeInsertBuilder } from "./merge.js";
import { type IntoVector, Query, type VectorQuery } from "./query.js";

/**
 * An open table, shared by every `Table` for it. The engine lets one writer open a table, while
 * programs written for LanceDB open the same one freely.
 * @internal
 */
export class Shared {
  private users = 0;
  private closing: Promise<void> | null = null;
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

  use(): void {
    this.users++;
  }

  release(): Promise<void> {
    this.users--;
    return this.users <= 0 ? this.close() : Promise.resolve();
  }

  close(): Promise<void> {
    if (!this.closing) {
      this.closing = this.driver.closeTable(this.handle);
      const done = (): void => this.forget();
      this.closing.then(done, done);
    }
    return this.closing;
  }
}

/** What `Table.update` sets, and where. Without `where` it changes every row. */
export interface UpdateOptions {
  values: Map<string, unknown> | Record<string, unknown>;
  where?: string;
}

export interface UpdateResult {
  rowsUpdated: number;
}

/** Closes a table whose last `Table` was dropped without `close`. */
const dropped = new FinalizationRegistry<Shared>((shared) => {
  shared.release().catch(() => {});
});

function sameFields(a: ColumnField[], b: ColumnField[]): boolean {
  const text = (fields: ColumnField[]): string => JSON.stringify(fields.map((f) => [f.name, f.kind, f.nullable, ...f.metadata]));
  return text(a) === text(b);
}

export class Table implements AsyncDisposable {
  private isClosed = false;

  /** @internal */
  constructor(
    readonly name: string,
    private readonly driver: Driver,
    private readonly shared: Shared,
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
    await this.shared.release();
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

  /** Adds rows. They are on disk, and searchable, when this resolves. */
  async add(data: Data, options?: { mode?: "append" }): Promise<{ numRows: number }> {
    const { handle } = this.live();
    if (options?.mode && options.mode !== "append") {
      throw new ArteryError("Unsupported", 'To replace every row, use createTable with mode "overwrite"');
    }
    return this.withFields(async (fields) => {
      const rows = moreRows(data, fields);
      if (rows.batches.length === 0) throw new ArteryError("Invalid", "There are no rows to add");
      await this.driver.add(handle, encode(rows));
      return { numRows: rows.batches[0]!.rows };
    });
  }

  /** Sends rows made for the table's columns, and again if those turn out to have changed. */
  private async withFields<T>(send: (fields: ColumnField[]) => Promise<T>): Promise<T> {
    const { fields } = this.shared;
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
  async delete(predicate: string): Promise<{ numDeletedRows: number }> {
    const { handle } = this.live();
    if (typeof predicate !== "string" || predicate.trim() === "") throw new ArteryError("Invalid", "delete needs an expression; \"true\" matches every row");
    return { numDeletedRows: await this.driver.delete(handle, predicate) };
  }

  /**
   * Sets columns of the rows matching `where`, all in one step. The rows move to the end of the table, and
   * searches scan them until the next `optimize`.
   */
  async update(options: UpdateOptions): Promise<UpdateResult> {
    const { handle } = this.live();
    if (typeof options?.values !== "object" || options.values === null) {
      throw new ArteryError("Unsupported", "update takes { values, where }; expressions are not supported yet");
    }
    const values = options.values instanceof Map ? Object.fromEntries(options.values) : options.values;
    if (Object.keys(values).length === 0) throw new ArteryError("Invalid", "update needs at least one column to set");
    const where = JSON.stringify({ where: options.where });
    const { updated } = await this.withFields((fields) => this.driver.update(handle, where, encode(someRows([values], fields))));
    return { rowsUpdated: updated };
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

  /** Every row, until you narrow it. */
  query(): Query {
    return new Query({ search: async (query, vector) => this.driver.search(this.live().handle, query, vector) });
  }

  /** Searches by vector, or by text if `query` is a string. For both: `query().nearestTo(v).fullTextSearch(s)`. */
  search(query: string, queryType?: "auto" | "fts", ftsColumns?: string | string[]): Query;
  search(query: IntoVector, queryType?: "auto" | "vector"): VectorQuery;
  search(query: string | IntoVector, queryType = "auto", ftsColumns?: string | string[]): Query | VectorQuery {
    if (typeof query !== "string") {
      if (queryType === "fts") throw new ArteryError("Invalid", "Cannot perform full text search on a vector query");
      return this.vectorSearch(query);
    }
    if (queryType !== "auto" && queryType !== "fts") {
      const instead = "embed the text yourself, then use query().nearestTo(vector).fullTextSearch(text)";
      throw new ArteryError("Unsupported", `ArteryDB does not turn text into vectors; ${instead}`);
    }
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
    if (!field) throw new ArteryError("NotFound", `There is no column '${column}'`);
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

  /** Indexes rows added since the last time and drops deleted ones. */
  async optimize(): Promise<void> {
    await this.driver.optimize(this.live().handle);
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
    return this.shared;
  }
}
