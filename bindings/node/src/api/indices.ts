import type { DistanceType } from "./query.js";

export type Encoding = "f32" | "f16" | "i8" | "bit";

/** LanceDB's options for its many index types. Only `distanceType` means anything to ArteryDB. */
export interface VectorIndexOptions {
  distanceType?: DistanceType;
  [option: string]: unknown;
}

/**
 * How to index a column. ArteryDB has one vector index, a graph, so LanceDB's kinds choose how
 * vectors are stored: exactly for `ivfFlat`, and in 8 bits an element for the compressed kinds.
 */
export class Index {
  private constructor(
    /** @internal */ readonly metric?: DistanceType,
    /** @internal */ readonly encoding?: Encoding,
    /** @internal */ readonly filterColumn?: string,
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
    return new Index(options.distanceType, "f32");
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
  /** Text columns are always searchable. Indexing one makes searching it fast. */
  static fts(): Index {
    return new Index();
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
