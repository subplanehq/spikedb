import { ArteryError } from "./errors.js";
import type { DistanceType } from "./query.js";

export type Encoding = "f32" | "f16" | "i8" | "bit" | "u8";

/** LanceDB's options for its many index types. Only `distanceType` means anything to ArteryDB. */
export interface VectorIndexOptions {
  distanceType?: DistanceType;
  [option: string]: unknown;
}

/** How to split the text of a column into the words that searches match. */
export interface FtsOptions {
  /** `simple` (the default) splits at whatever is not a letter or digit, `whitespace` at spaces, `raw` not at all. */
  baseTokenizer?: "simple" | "whitespace" | "raw";
  /** Only English has stems and stop words here. For another language turn `stem` and `removeStopWords` off. */
  language?: string;
  /** Leaves out words of this many bytes or more. 40 unless you say otherwise. */
  maxTokenLength?: number;
  /** On unless you turn it off, as are the three below. */
  lowercase?: boolean;
  /** Matches other forms of a word: "refund" finds "refunds". */
  stem?: boolean;
  /** Leaves out words like "the". */
  removeStopWords?: boolean;
  /** Matches with and without accents: "cafe" finds "café". */
  asciiFolding?: boolean;
  /** Accepted and unused: there are no phrase queries. */
  withPosition?: boolean;
}

const WORDS = { simple: "letters", whitespace: "spaces", raw: "whole" };

/**
 * How to index a column. ArteryDB has one vector index, a graph, so LanceDB's kinds choose how
 * vectors are stored: exactly for `ivfFlat`, and in 8 bits an element for the compressed kinds.
 */
export class Index {
  private constructor(
    /** @internal */ readonly metric?: DistanceType,
    /** @internal */ readonly encoding?: Encoding,
    /** @internal */ readonly filterColumn?: string,
    /** @internal */ readonly text?: object,
  ) {}

  /**
   * ArteryDB's own spelling: an option left out keeps what the column has. `filterColumn` names a
   * column you often filter on with `=`. Vector searches with such a filter get faster, for about 60
   * bytes a row and a slower `optimize`. It stays on until you pass `""`.
   */
  static graph(options: { distanceType?: DistanceType; encoding?: Encoding; filterColumn?: string } = {}): Index {
    return new Index(options.distanceType, options.encoding, options.filterColumn);
  }
  static ivfFlat(options: VectorIndexOptions = {}): Index {
    // `hamming` is for vectors of bytes, which are stored one way only.
    return new Index(options.distanceType, options.distanceType === "hamming" ? "u8" : "f32");
  }
  static ivfPq(options: VectorIndexOptions = {}): Index {
    return new Index(options.distanceType, "i8");
  }
  static hnswPq(options: VectorIndexOptions = {}): Index {
    return new Index(options.distanceType, "i8");
  }
  static hnswSq(options: VectorIndexOptions = {}): Index {
    return new Index(options.distanceType, "i8");
  }
  /** Picks a text column: searches that name no column search the picked ones, or all while none is. */
  static fts(options: FtsOptions = {}): Index {
    const { baseTokenizer = "simple", language = "English", maxTokenLength = 40, stem = true, removeStopWords = true } = options;
    if (!Object.hasOwn(WORDS, baseTokenizer)) throw new ArteryError("Unsupported", `ArteryDB has no '${baseTokenizer}' tokenizer`);
    if (language.toLowerCase() !== "english" && (stem || removeStopWords)) {
      throw new ArteryError("Unsupported", `ArteryDB knows no ${language} stems or stop words; turn stem and removeStopWords off`);
    }
    return new Index(undefined, undefined, undefined, {
      words: WORDS[baseTokenizer],
      lower_case: options.lowercase ?? true,
      stem,
      drop_stop_words: removeStopWords,
      fold_accents: options.asciiFolding ?? true,
      // The engine's 0 means any length.
      max_len: maxTokenLength > 65535 ? 0 : Math.max(maxTokenLength, 1),
    });
  }
  /** Filters need no index. This is accepted, so that code written for LanceDB runs. */
  static btree(): Index {
    return new Index();
  }
  static bitmap(): Index {
    return new Index();
  }
}

export interface IndexOptions {
  config?: Index;
  /** Always true in ArteryDB: a column has one index, and indexing it again replaces that. */
  replace?: boolean;
}
