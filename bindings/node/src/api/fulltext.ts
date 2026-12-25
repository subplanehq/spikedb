import { ArteryError } from "./errors.js";

export enum Operator {
  And = "AND",
  Or = "OR",
}

export enum Occur {
  Should = "SHOULD",
  Must = "MUST",
  MustNot = "MUST_NOT",
}

export enum FullTextQueryType {
  Match = "match",
  MatchPhrase = "match_phrase",
  Boost = "boost",
  MultiMatch = "multi_match",
  CombinedFields = "combined_fields",
  Boolean = "boolean",
}

/** What to look for in text, for `fullTextSearch` and `search`: one of the classes below. */
export abstract class FullTextQuery {
  /** @internal The query's `text` in `docs/abi.md`. */
  abstract readonly inner: object;
  abstract queryType(): FullTextQueryType;
}

export interface MatchOptions {
  /** Multiplies the scores. */
  boost?: number;
  /**
   * How many characters of a word may differ. With more than 0, as in LanceDB, the words of the query are not
   * lower-cased or turned into stems first: "running" is far from "run", which a column that stems has for it.
   */
  fuzziness?: number;
  /** The most words to look for instead, the first by the alphabet. 50 unless you say otherwise. */
  maxExpansions?: number;
  /** Whether a row needs all words, or any, which is the default. */
  operator?: Operator;
  /** How many characters at the start of a word have to be the same. */
  prefixLength?: number;
}

/** Rows with the words of `query`, in any order. */
export class MatchQuery extends FullTextQuery {
  /** @internal */
  readonly inner: object;
  constructor(query: string, column: string, options: MatchOptions = {}) {
    super();
    this.inner = match(query, column, options);
  }
  queryType(): FullTextQueryType {
    return FullTextQueryType.Match;
  }
}

/**
 * Rows where the words of `query` follow each other, each with up to `slop` words more before it. The column
 * has to be indexed with `withPosition`.
 */
export class PhraseQuery extends FullTextQuery {
  /** @internal */
  readonly inner: object;
  constructor(query: string, column: string, options: { slop?: number } = {}) {
    super();
    this.inner = { phrase: query, column, slop: options.slop };
  }
  queryType(): FullTextQueryType {
    return FullTextQueryType.MatchPhrase;
  }
}

/** The rows of `positive`. Their scores go down by `negativeBoost`, 0.5 by default, times what `negative` gives them. */
export class BoostQuery extends FullTextQuery {
  /** @internal */
  readonly inner: object;
  constructor(positive: FullTextQuery, negative: FullTextQuery, options: { negativeBoost?: number } = {}) {
    super();
    this.inner = { positive: positive.inner, negative: negative.inner, negative_boost: options.negativeBoost };
  }
  queryType(): FullTextQueryType {
    return FullTextQueryType.Boost;
  }
}

/** Looks for the words of `query` in each column. A row has the score of its best one. */
export class MultiMatchQuery extends FullTextQuery {
  /** @internal */
  readonly inner: object;
  constructor(query: string, columns: string[], options: { boosts?: number[]; operator?: Operator } = {}) {
    super();
    const { boosts, operator } = options;
    if (boosts && boosts.length !== columns.length) throw new ArteryError("Invalid", "boosts mismatch");
    this.inner = { best_of: columns.map((column, i) => match(query, column, { boost: boosts?.[i], operator })) };
  }
  queryType(): FullTextQueryType {
    return FullTextQueryType.MultiMatch;
  }
}

/** Looks for the words of `query` across `columns`, scored as one combined BM25F field. */
export class CombinedFieldsQuery extends FullTextQuery {
  /** @internal */
  readonly inner: object;
  constructor(query: string, columns: string[], options: { boosts?: number[]; operator?: Operator } = {}) {
    super();
    const { boosts, operator } = options;
    if (!columns.length || (boosts && (boosts.length !== columns.length || boosts.some((b) => !(b >= 1 && b < Infinity))))) {
      throw new ArteryError("Invalid", "Invalid combined columns or boosts");
    }
    this.inner = { combined: query, columns, boosts, operator: operator?.toLowerCase() };
  }
  queryType(): FullTextQueryType {
    return FullTextQueryType.CombinedFields;
  }
}

/** Rows that every `Must` finds, or without one any `Should`, and no `MustNot`. The first two add up to the score. */
export class BooleanQuery extends FullTextQuery {
  /** @internal */
  readonly inner: object;
  constructor(queries: [Occur, FullTextQuery][]) {
    super();
    const odd = queries.find(([occur]) => !Object.values(Occur).includes(occur));
    if (odd) throw new ArteryError("Invalid", `Bad Occur: ${odd[0]}`);
    const of = (occur: Occur) => queries.filter((q) => q[0] === occur).map((q) => q[1].inner);
    this.inner = { must: of(Occur.Must), should: of(Occur.Should), must_not: of(Occur.MustNot) };
  }
  queryType(): FullTextQueryType {
    return FullTextQueryType.Boolean;
  }
}

/** Without options that were left out, which JSON drops. */
function match(query: string, column: string, options: MatchOptions): object {
  const { boost, fuzziness, maxExpansions, operator, prefixLength } = options;
  return { match: query, column, boost, fuzziness, max_expansions: maxExpansions, operator: operator?.toLowerCase(), prefix_length: prefixLength };
}

/** The `text` of a query, and its `text_column` if that is one. */
export function textFor(query: string | FullTextQuery, columns: string[]): { text: unknown; text_column?: string } {
  if (query instanceof FullTextQuery) return { text: query.inner, text_column: columns.length === 1 ? columns[0] : undefined };
  if (typeof query !== "string") throw new ArteryError("Invalid", "Bad text query");
  if (columns.length < 2) return { text: query, text_column: columns[0] };
  const quoted = query.length > 1 && query.startsWith('"') && query.endsWith('"');
  return { text: { best_of: columns.map((column) => (quoted ? { phrase: query.slice(1, -1), column } : { match: query, column })) } };
}
