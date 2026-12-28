export { Connection, type CreateTableOptions, type TableNamesOptions } from "./connection.js";
export { type Data, List, type SchemaLike, Vector } from "./data.js";
export { ArteryError, type ErrorKind } from "./errors.js";
export {
  BooleanQuery, BoostQuery, CombinedFieldsQuery, FullTextQuery, FullTextQueryType, type MatchOptions, MatchQuery, MultiMatchQuery, Occur, Operator, PhraseQuery,
} from "./fulltext.js";
export { type Encoding, type FtsOptions, Index, type IndexOptions, type VectorIndexOptions } from "./indices.js";
export { MergeInsertBuilder, type MergeResult } from "./merge.js";
export { type DistanceType, type IntoVector, Query, type Reranker, type ReturnScore, VectorQuery } from "./query.js";
export {
  type AddColumnsSql, type BranchDiff, Branches, type BranchMetadata, type CherryPickResult, type ColumnAlteration,
  type CreateBranchOptions, type IndexStatistics, Table, type UpdateOptions, type UpdateResult,
} from "./table.js";
export type { OptimizeOptions, Tags, Version, WriteResult } from "./versions.js";
export * as rerankers from "./rerankers.js";
