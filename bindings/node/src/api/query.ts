import type { RecordBatch, Table as ArrowTable } from "apache-arrow";
import { type Pick, queryVector, toArrow, toObjects } from "./data.js";
import { ArteryError } from "./errors.js";
import { type FullTextQuery, textFor } from "./fulltext.js";
import { decode, type Rows } from "./ipc.js";

export type IntoVector = Float32Array | Float64Array | Uint8Array | number[] | Promise<Float32Array | Float64Array | Uint8Array | number[]>;
export type DistanceType = "l2" | "cosine" | "dot" | "hamming";

export type ReturnScore = "relevance" | "all";

/** Merges the rankings of a search. Make a built-in one with `rerankers`, or supply custom callbacks. */
export interface Reranker {
  /** The `fusion` field of the query in `docs/abi.md`. */
  readonly fusion?: object;
  readonly returnScore?: ReturnScore;
  rerankHybrid?(query: string, vec: unknown[], fts: unknown[]): Promise<unknown[]> | unknown[];
  rerankVector?(query: string, vec: unknown[]): Promise<unknown[]> | unknown[];
  rerankFts?(query: string, fts: unknown[]): Promise<unknown[]> | unknown[];
}

function scoreMode(s: ReturnScore): ReturnScore {
  if (s !== "relevance" && s !== "all") throw new ArteryError("Invalid", `returnScore: ${s}`);
  return s;
}

/** Reciprocal rank fusion, which is also what a hybrid search does without a reranker. */
export class RRFReranker implements Reranker {
  private constructor(readonly fusion: object, readonly returnScore: ReturnScore) {}
  static async create(k = 60, returnScore: ReturnScore = "relevance"): Promise<RRFReranker> {
    if (!(k >= 0 && k < Infinity)) throw new ArteryError("Invalid", `k: ${k}`);
    return new RRFReranker({ rrf: { k } }, scoreMode(returnScore));
  }
}

/** `weight` of the vector score plus `1 - weight` of the text score, each first scaled to 0..1. */
export class LinearCombinationReranker implements Reranker {
  private constructor(readonly fusion: object, readonly returnScore: ReturnScore) {}
  static async create(weight = 0.7, returnScore: ReturnScore = "relevance"): Promise<LinearCombinationReranker> {
    if (!(weight >= 0 && weight <= 1)) throw new ArteryError("Invalid", `weight: ${weight}`);
    return new LinearCombinationReranker({ linear: { weight } }, scoreMode(returnScore));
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
  protected range: [number | undefined, number | undefined] | null = null;
  /** Names, each with the column or expression that gives it. */
  private columns: Map<string, string> | null = null;
  /** Whether those are only column names. */
  private plain = true;
  private wanted: number | null = null;
  private skipped = 0;
  private rowId = false;
  private rr?: Reranker;
  private rq?: string;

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
      throw new ArteryError("Invalid", `select: ${columns}`);
    }
    if (typeof columns === "string") this.columns = new Map([[columns, columns]]);
    else if (Array.isArray(columns)) this.columns = new Map(columns.map((name) => [name, name]));
    else this.columns = columns instanceof Map ? new Map(columns) : new Map(Object.entries(columns));
    this.plain = typeof columns === "string" || Array.isArray(columns);
    if (!this.plain) {
      for (const [name, source] of this.columns) {
        if (typeof source !== "string") throw new ArteryError("Invalid", `expr: ${source}`);
        if (COMPUTED.includes(name) && name !== source) throw new ArteryError("Invalid", `reserved: ${name}`);
      }
    }
    return this;
  }

  /** Only rows for which this SQL expression holds. It applies before ranking unless `postfilter()` is called. */
  where(predicate: string): this {
    // Left out of the query, a missing filter would return every row.
    if (typeof predicate !== "string") throw new ArteryError("Invalid", `where: ${predicate}`);
    this.params.filter = predicate;
    return this;
  }

  /** The older name of `where`. */
  filter(predicate: string): this {
    return this.where(predicate);
  }

  /** Applies `where` after ranking instead of before. */
  postfilter(): this {
    this.params.postfilter = true;
    return this;
  }

  /** Accepted for LanceDB compatibility. */
  fastSearch(): this {
    return this;
  }

  /** Accepted for LanceDB compatibility. */
  bypassVectorIndex(): this {
    return this;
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

  /** Sorts results by column or expression, ascending with nulls last by default. */
  orderBy(ordering: string | string[] | { column: string; ascending?: boolean; nullsFirst?: boolean }[]): this {
    this.params.order_by = (Array.isArray(ordering) ? ordering : [ordering]).map((o) =>
      typeof o === "string" ? o : { column: o.column, ascending: o.ascending, nulls_first: o.nullsFirst },
    );
    return this;
  }

  /** Also returns each row's `_rowid`. */
  withRowId(): this {
    this.rowId = true;
    return this;
  }

  /** How to rerank or merge search rankings. */
  rerank(reranker: Reranker, queryString?: string): this {
    if (reranker?.fusion) {
      this.rr = undefined;
      this.params.fusion = reranker.fusion;
      if (reranker.returnScore === "all") (this.params.return_score = "all"), (this.rowId = true);
      else delete this.params.return_score;
    } else if (reranker?.rerankHybrid || reranker?.rerankVector || reranker?.rerankFts) {
      this.rr = reranker;
      this.rq = queryString;
    } else throw new ArteryError("Unsupported", "reranker");
    return this;
  }

  /**
   * Ranks by BM25 against string columns, by default all or those picked by `Index.fts`. A row has the score
   * of its best one. A string in double quotes is a phrase.
   */
  fullTextSearch(query: string | FullTextQuery, options?: { columns?: string | string[] }): this {
    const columns = typeof options?.columns === "string" ? [options.columns] : (options?.columns ?? []);
    Object.assign(this.params, textFor(query, columns));
    return this;
  }

  nearestToText(query: string | FullTextQuery, columns?: string[]): this {
    return this.fullTextSearch(query, { columns });
  }

  /** Ranks by distance to `vector`. Together with `fullTextSearch` this is a hybrid search. */
  nearestTo(vector: IntoVector): VectorQuery {
    return new VectorQuery(this.source, this, vector);
  }

  async toArray(): Promise<any[]> {
    if (!this.rr) {
      const { rows, picks, skip, take } = await this.run();
      return toObjects(rows, picks, skip, take);
    }
    const r = this.rr;
    const v = this.vector !== null;
    const t = this.params.text !== undefined;
    const limit = this.limitOf();
    const k = Math.min(limit + this.skipped, MAX_LIMIT);
    if (!v && !t) throw new ArteryError("Invalid", "rerank");
    if (v && !t && !this.rq) throw new ArteryError("Invalid", "queryString");
    if (!(v && t ? r.rerankHybrid : v ? r.rerankVector : r.rerankFts)) throw new ArteryError("Unsupported", "reranker");
    const leg = (uv: boolean, ut: boolean) => {
      const q = new Query(this.source, this);
      Object.assign(q, {
        rr: undefined,
        rowId: true,
        skipped: 0,
        wanted: v && t ? Math.max(k, Number(this.params.ef) || 64) : k,
        vector: uv ? q.vector : null,
      });
      Object.assign(q.params, { text: ut ? q.params.text : undefined, fusion: undefined, return_score: undefined });
      return q.toArray();
    };
    const qs = this.rq ?? (typeof this.params.text === "string" ? this.params.text : JSON.stringify(this.params.text));
    const out = v && t
      ? await r.rerankHybrid!(qs, await leg(true, false), await leg(false, true))
      : v ? await r.rerankVector!(qs, await leg(true, false))
        : await r.rerankFts!(qs, await leg(false, true));
    return out.slice(this.skipped, this.skipped + limit);
  }

  /** The result as an Arrow table. Needs the `apache-arrow` package. */
  async toArrow(): Promise<ArrowTable> {
    if (this.rr) throw new ArteryError("Unsupported", "reranker");
    const { rows, picks, skip, take } = await this.run();
    return toArrow(rows, picks, skip, take);
  }

  async *[Symbol.asyncIterator](): AsyncGenerator<RecordBatch, void, undefined> {
    yield* (await this.toArrow()).batches;
  }

  private limitOf(): number {
    const ranked = this.vector !== null || this.params.text !== undefined;
    const limit = this.wanted ?? (ranked ? DEFAULT_LIMIT : MAX_LIMIT);
    if (ranked && limit === 0) throw new ArteryError("Invalid", "limit");
    return limit;
  }

  private async run(): Promise<{ rows: Rows; picks: Pick[]; skip: number; take?: number }> {
    const want = Math.min(this.limitOf() + this.skipped, MAX_LIMIT);
    const names = this.columns ? [...this.columns.keys()].filter((name) => !COMPUTED.includes(name)) : undefined;
    const query = {
      ...this.params,
      limit: want,
      select: this.plain ? names : [],
      compute: this.plain ? undefined : Object.fromEntries(names!.map((name) => [name, this.columns!.get(name)])),
    };
    const vector = await this.vector;
    for (;;) {
      const rows = decode(await this.source.search(JSON.stringify(query), vector));
      if (!this.range) return { rows, picks: this.pick(rows), skip: this.skipped };
      const i = rows.fields.findIndex((f) => f.name === "_distance");
      const ds = rows.batches.flatMap((b) => [...(b.columns[i]!.values as Float32Array)]);
      const n = ds.length;
      const at = (x: number | null | undefined, end: number) => (x == null ? end : ((j) => (j < 0 ? n : j))(ds.findIndex((d) => d >= x)));
      const start = at(this.range[0], 0);
      const stop = at(this.range[1], n);
      const count = Math.min(Math.max(stop - start, 0), want);
      if (count === want || stop < n || n < query.limit || query.limit === MAX_LIMIT) {
        return { rows, picks: this.pick(rows), skip: this.skipped + start, take: Math.max(count - this.skipped, 0) };
      }
      query.limit = Math.min(query.limit * 4, MAX_LIMIT);
    }
  }

  private pick(rows: Rows): Pick[] {
    const names = rows.fields.map((f) => f.name);
    const wanted = this.columns?.keys() ?? names.filter((name) => !COMPUTED.includes(name));
    const picks = [...wanted].map((name) => {
      const from = names.indexOf(name);
      if (from < 0) throw new ArteryError("NotFound", `No column '${name}'`);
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

  /** Keeps rows with `lowerBound <= _distance < upperBound`. */
  distanceRange(lowerBound?: number, upperBound?: number): this {
    if (this.params.text !== undefined) throw new ArteryError("Invalid", "distanceRange");
    this.range = lowerBound == null && upperBound == null ? null : [lowerBound, upperBound];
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
}

function whole(value: number, what: string): number {
  if (!Number.isInteger(value) || value < 0 || value > MAX_LIMIT) {
    throw new ArteryError("Invalid", `${what}: ${value}`);
  }
  return value;
}
