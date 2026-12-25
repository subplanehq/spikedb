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
  /**
   * What a word is. `simple` (the default): a run of letters and digits. `whitespace`: what is between spaces.
   * `raw`: the whole text. `ngram`: every few characters, to find parts of words. `code`: a name in a program.
   * `icu`: words by Unicode's rules, and by dictionaries for Chinese, Japanese, Thai, Lao, Khmer and Burmese, less
   * the stop words of every language. `icu/split`: those cut again at all but letters and digits. A browser has neither.
   */
  baseTokenizer?: "simple" | "whitespace" | "raw" | "ngram" | "code" | "icu" | "icu/split";
  /**
   * What stems and stop words go by: English, Arabic, Danish, Dutch, Finnish, French, German, Greek, Hungarian,
   * Italian, Norwegian, Portuguese, Romanian, Russian, Spanish, Swedish, Tamil or Turkish. A browser has English
   * only, and refuses the others unless `stem` and `removeStopWords` are off.
   */
  language?: string;
  /** Leaves out words of this many bytes or more. 40 unless you say otherwise. */
  maxTokenLength?: number;
  /** On unless you turn it off, as are the three below. `ngram` and `code` have `stem` and `removeStopWords` off. */
  lowercase?: boolean;
  /** Matches other forms of a word: "refund" finds "refunds". */
  stem?: boolean;
  /** Leaves out words like "the". */
  removeStopWords?: boolean;
  /** Matches with and without accents: "cafe" finds "café". */
  asciiFolding?: boolean;
  /** For `ngram`: the fewest and most characters in a word, 3 unless you say otherwise. */
  ngramMinLength?: number;
  ngramMaxLength?: number;
  /** For `ngram`: only what the text starts with. */
  prefixOnly?: boolean;
  /** For `code`: whether `parseHTTP2` is also `parse`, `HTTP` and `2`. */
  splitIdentifiers?: boolean;
  /** For `code`: whether that splits digits from letters. On unless you turn it off. */
  splitOnNumerics?: boolean;
  /** For `code`: whether a name that is split is also kept whole. On unless you turn it off. */
  preserveOriginal?: boolean;
  /** For `code`: whether operators like `->` are words. */
  indexOperators?: boolean;
  /** Leaves out these in place of the language's. They are compared with words after stemming, as in LanceDB. */
  customStopWords?: string[];
  /** Stores where each word is, which phrases need. The index takes about 60% more room. */
  withPosition?: boolean;
}

const WORDS = { simple: "letters", whitespace: "spaces", raw: "whole", ngram: "grams", code: "code", icu: "icu", "icu/split": "icu_split" };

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
    const { baseTokenizer = "simple", language = "English", maxTokenLength = 40 } = options;
    if (!Object.hasOwn(WORDS, baseTokenizer)) throw new ArteryError("Unsupported", `ArteryDB has no '${baseTokenizer}' tokenizer`);
    const plain = baseTokenizer === "ngram" || baseTokenizer === "code";
    // The engine refuses those that do not go with the tokenizer. JSON leaves out what is undefined.
    const { ngramMinLength, ngramMaxLength, prefixOnly, splitIdentifiers, splitOnNumerics, preserveOriginal, indexOperators } = options;
    return new Index(undefined, undefined, undefined, {
      words: WORDS[baseTokenizer],
      language: language.toLowerCase(),
      lower_case: options.lowercase ?? true,
      stem: options.stem ?? !plain,
      drop_stop_words: options.removeStopWords ?? !plain,
      fold_accents: options.asciiFolding ?? true,
      // The engine's 0 means any length.
      max_len: maxTokenLength > 65535 ? 0 : Math.max(maxTokenLength, 1),
      min_gram: ngramMinLength,
      max_gram: ngramMaxLength,
      prefix_only: prefixOnly,
      split_names: splitIdentifiers,
      split_digits: splitOnNumerics,
      keep_whole: preserveOriginal,
      operators: indexOperators,
      positions: options.withPosition,
      stop_words: options.customStopWords,
    });
  }
  /** Filters need no index. This is accepted, so that code written for LanceDB runs. */
  static btree(): Index {
    return new Index();
  }
  static bitmap(): Index {
    return new Index();
  }
  static labelList(): Index {
    return new Index();
  }
}

export interface IndexOptions {
  config?: Index;
  /** Always true in ArteryDB: a column has one index, and indexing it again replaces that. */
  replace?: boolean;
}
