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
  baseTokenizer?: "simple" | "whitespace" | "raw" | "ngram" | "code" | "icu" | "icu/split";
  language?: string;
  maxTokenLength?: number;
  lowercase?: boolean;
  stem?: boolean;
  removeStopWords?: boolean;
  asciiFolding?: boolean;
  ngramMinLength?: number;
  ngramMaxLength?: number;
  prefixOnly?: boolean;
  splitIdentifiers?: boolean;
  splitOnNumerics?: boolean;
  preserveOriginal?: boolean;
  indexOperators?: boolean;
  customStopWords?: string[];
  withPosition?: boolean;
}

const WORDS = { simple: "letters", whitespace: "spaces", raw: "whole", ngram: "grams", code: "code", icu: "icu", "icu/split": "icu_split" };

/**
 * How to index a column. ArteryDB has one vector index, a graph, so LanceDB's kinds choose how
 * vectors are stored: exactly for `ivfFlat`, and in 8 bits an element for the compressed kinds.
 */
export class Index {
  private constructor(
    readonly metric?: DistanceType,
    readonly encoding?: Encoding,
    readonly filterColumn?: string,
    readonly text?: object,
  ) {}

  static graph(options: { distanceType?: DistanceType; encoding?: Encoding; filterColumn?: string } = {}): Index {
    return new Index(options.distanceType, options.encoding, options.filterColumn);
  }
  static ivfFlat(options: VectorIndexOptions = {}): Index {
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
  static fts(options: FtsOptions = {}): Index {
    const { baseTokenizer = "simple", language = "English", maxTokenLength = 40 } = options;
    if (!Object.hasOwn(WORDS, baseTokenizer)) throw new ArteryError("Unsupported", `ArteryDB has no '${baseTokenizer}' tokenizer`);
    const plain = baseTokenizer === "ngram" || baseTokenizer === "code";
    const { ngramMinLength, ngramMaxLength, prefixOnly, splitIdentifiers, splitOnNumerics, preserveOriginal, indexOperators } = options;
    return new Index(undefined, undefined, undefined, {
      words: WORDS[baseTokenizer],
      language: language.toLowerCase(),
      lower_case: options.lowercase ?? true,
      stem: options.stem ?? !plain,
      drop_stop_words: options.removeStopWords ?? !plain,
      fold_accents: options.asciiFolding ?? true,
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
  replace?: boolean;
}
