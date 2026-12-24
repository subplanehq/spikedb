import type { RecordBatch, Table as ArrowTable } from "apache-arrow";
import { type Pick, queryVector, toArrow, toObjects } from "./data.js";
import { ArteryError } from "./errors.js";
import { decode, type Rows } from "./ipc.js";

export type IntoVector = Float32Array | Float64Array | Uint8Array | number[] | Promise<Float32Array | Float64Array | Uint8Array | number[]>;
export type DistanceType = "l2" | "cosine" | "dot" | "hamming";

/** Merges the two halves of a hybrid search. Make one with `rerankers`. */
export interface Reranker {
  /** The `fusion` field of the query in `docs/abi.md`. */
  readonly fusion: object;
}

/** Reciprocal rank fusion, which is also what a hybrid search does without a reranker. */
export class RRFReranker implements Reranker {
  private constructor(readonly fusion: object) {}
  static async create(k = 60): Promise<RRFReranker> {
    if (!(k >= 0 && k < Infinity)) throw new ArteryError("Invalid", `k must be 0 or more, not ${k}`);
    return new RRFReranker({ rrf: { k } });
  }
}

/** `weight` of the vector score plus `1 - weight` of the text score, each first scaled to 0..1. */
export class LinearCombinationReranker implements Reranker {
  private constructor(readonly fusion: object) {}
  static async create(weight = 0.7): Promise<LinearCombinationReranker> {
    if (!(weight >= 0 && weight <= 1)) throw new ArteryError("Invalid", `weight must be from 0 to 1, not ${weight}`);
    return new LinearCombinationReranker({ linear: { weight } });
  }
}

/** What a query needs from its table. */
export interface Source {
  search(query: string, vector: Float32Array | null): Promise<Uint8Array>;
}

const MAX_LIMIT = 0xffff_ffff;
const DEFAULT_LIMIT = 10;
/** Columns the engine computes rather than stores. */
const COMPUTED = ["_rowid", "_distance", "_score", "_relevance_score"];

/** A search being described. Nothing runs until it is awaited through `toArray`, `toArrow` or `for await`. */
export class Query implements AsyncIterable<RecordBatch> {
  protected readonly params: Record<string, unknown> = {};
  protected vector: Promise<Float32Array> | null = null;
  /** Names, each with the column or expression that gives it. */
  private columns: Map<string, string> | null = null;
  /** Whether those are only column names. */
  private plain = true;
  private wanted: number | null = null;
  private skipped = 0;
  private rowId = false;

  /** @internal */
  constructor(protected readonly source: Source, from?: Query) {
    if (from) {
      Object.assign(this, from);
      this.params = { ...from.params };
    }
  }

  /**
   * Columns to return, all of them by default. An object or map holds SQL expressions by name:
   * `{ title: "text", days: "hours / 24", closeness: "1 - _distance" }`.
   */
  select(columns: string | string[] | Map<string, string> | Record<string, string>): this {
    if (typeof columns !== "string" && (typeof columns !== "object" || columns === null)) {
      throw new ArteryError("Invalid", `select takes column names, not ${columns}`);
    }
    if (typeof columns === "string") this.columns = new Map([[columns, columns]]);
    else if (Array.isArray(columns)) this.columns = new Map(columns.map((name) => [name, name]));
    else this.columns = columns instanceof Map ? new Map(columns) : new Map(Object.entries(columns));
    this.plain = typeof columns === "string" || Array.isArray(columns);
    if (!this.plain) {
      for (const [name, source] of this.columns) {
        if (typeof source !== "string") throw new ArteryError("Invalid", `An expression is a string, not ${source}`);
        if (COMPUTED.includes(name) && name !== source) throw new ArteryError("Invalid", `select cannot name a column '${name}'`);
      }
    }
    return this;
  }

  /** Only rows for which this SQL expression holds. It applies before ranking. */
  where(predicate: string): this {
    // Left out of the query, a missing filter would return every row.
    if (typeof predicate !== "string") throw new ArteryError("Invalid", `where takes a string, not ${predicate}`);
    this.params.filter = predicate;
    return this;
  }

  /** The older name of `where`. */
  filter(predicate: string): this {
    return this.where(predicate);
  }

  /** The most rows to return: 10 by default for a search, and all of them otherwise. */
  limit(limit: number): this {
    this.wanted = limit < 0 ? MAX_LIMIT : whole(limit, "limit");
    return this;
  }

  /** Best rows to pass over first. */
  offset(offset: number): this {
    this.skipped = whole(offset, "offset");
    return this;
  }

  /** Also returns each row's `_rowid`. */
  withRowId(): this {
    this.rowId = true;
    return this;
  }

  /** Ranks by BM25 against one string column, or without `columns` against whichever fits best. */
  fullTextSearch(query: string, options?: { columns?: string | string[] }): this {
    const columns = typeof options?.columns === "string" ? [options.columns] : (options?.columns ?? []);
    if (columns.length > 1) {
      throw new ArteryError("Unsupported", "Text search takes one column, or none to search them all");
    }
    if (typeof query !== "string") throw new ArteryError("Unsupported", "Text search takes a string");
    this.params.text = query;
    if (columns.length === 1) this.params.text_column = columns[0];
    return this;
  }

  nearestToText(query: string, columns?: string[]): this {
    return this.fullTextSearch(query, { columns });
  }

  /** Ranks by distance to `vector`. Together with `fullTextSearch` this is a hybrid search. */
  nearestTo(vector: IntoVector): VectorQuery {
    return new VectorQuery(this.source, this, vector);
  }

  async toArray(): Promise<any[]> {
    const { rows, picks } = await this.run();
    return toObjects(rows, picks, this.skipped);
  }

  /** The result as an Arrow table. Needs the `apache-arrow` package. */
  async toArrow(): Promise<ArrowTable> {
    const { rows, picks } = await this.run();
    return toArrow(rows, picks, this.skipped);
  }

  async *[Symbol.asyncIterator](): AsyncGenerator<RecordBatch, void, undefined> {
    yield* (await this.toArrow()).batches;
  }

  private async run(): Promise<{ rows: Rows; picks: Pick[] }> {
    const ranked = this.vector !== null || this.params.text !== undefined;
    const limit = this.wanted ?? (ranked ? DEFAULT_LIMIT : MAX_LIMIT);
    if (ranked && limit === 0) throw new ArteryError("Invalid", "limit must be positive");
    const names = this.columns ? [...this.columns.keys()].filter((name) => !COMPUTED.includes(name)) : undefined;
    const query = {
      ...this.params,
      limit: Math.min(limit + this.skipped, MAX_LIMIT),
      select: this.plain ? names : [],
      compute: this.plain ? undefined : Object.fromEntries(names!.map((name) => [name, this.columns!.get(name)])),
    };
    const rows = decode(await this.source.search(JSON.stringify(query), await this.vector));
    return { rows, picks: this.pick(rows) };
  }

  private pick(rows: Rows): Pick[] {
    const names = rows.fields.map((f) => f.name);
    const wanted = this.columns?.keys() ?? names.filter((name) => !COMPUTED.includes(name));
    const picks = [...wanted].map((name) => {
      const from = names.indexOf(name);
      if (from < 0) throw new ArteryError("NotFound", `This search has no column '${name}'`);
      return { from, name };
    });
    // As in LanceDB, the score comes along whether or not it was selected.
    for (const [from, name] of names.entries()) {
      if (!COMPUTED.includes(name) || (name === "_rowid" && !this.rowId)) continue;
      if (!picks.some((pick) => pick.from === from)) picks.push({ from, name });
    }
    return picks;
  }
}

/** A search by distance, alone or with text. */
export class VectorQuery extends Query {
  /** @internal */
  constructor(source: Source, from: Query, vector: IntoVector) {
    super(source, from);
    this.vector = Promise.resolve(vector).then(queryVector);
    // Reported when the query runs; until then a rejection has nobody to catch it.
    this.vector.catch(() => {});
  }

  /** Which vector column to search. Needed only when the table has several. */
  column(column: string): this {
    this.params.vector_column = column;
    return this;
  }

  /** How to compare vectors: by default as the column's index does, which is `l2` unless you chose, or
   * `hamming` for vectors of bytes, which have no other. */
  distanceType(distanceType: DistanceType): this {
    this.params.metric = distanceType;
    return this;
  }

  /** Candidates to keep while searching, 64 by default. More finds more of the true neighbors, slower. */
  ef(ef: number): this {
    this.params.ef = whole(ef, "ef");
    return this;
  }

  /** Tunes a kind of index ArteryDB does not have. Accepted, so that code written for LanceDB runs. */
  nprobes(_nprobes: number): this {
    return this;
  }

  /** As `nprobes`: accepted, and does nothing. */
  refineFactor(_refineFactor: number): this {
    return this;
  }

  /** How to merge a hybrid search's two rankings. */
  rerank(reranker: Reranker): this {
    if (!reranker?.fusion) throw new ArteryError("Unsupported", "Only the rerankers in this package can be used");
    this.params.fusion = reranker.fusion;
    return this;
  }
}

function whole(value: number, what: string): number {
  if (!Number.isInteger(value) || value < 0 || value > MAX_LIMIT) {
    throw new ArteryError("Invalid", `${what} must be a whole number, not ${value}`);
  }
  return value;
}
