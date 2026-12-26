import { type Connection, connectWith } from "./api/connection.js";
import "./api/branches.js";
import { NativeDriver } from "./driver.js";
import { embedHook } from "./embeddings.js";

export * from "./api/index.js";
export {
  EMBEDDING_METADATA_KEY,
  type EmbeddingFieldSpec,
  EmbeddingFunction,
  type EmbeddingFunctionConstructor,
  type EmbeddingFunctionMetadata,
  EmbeddingFunctionRegistry,
  getRegistry,
  LanceSchema,
  register,
  type VectorFieldOptions,
} from "./embeddings.js";

export interface ConnectOptions {
  /** The directory that holds the tables. */
  uri: string;
  /**
   * Whether tables run `optimize` by themselves, on one thread in the background, once 10,000 new rows wait
   * for it. On by default. It counts for a table that is not open in this process yet.
   */
  autoOptimize?: boolean;
  /** S3 client options (credentials, endpoint, allow_http, cache_dir, ...) for s3:// URIs. */
  storageOptions?: Record<string, string>;
  /**
   * Whether tables opened from this connection check every segment's section checksums while opening.
   * Off by default, when opening checks only the log, manifest and segment headers.
   */
  verifyOnOpen?: boolean;
}

let driver: NativeDriver | undefined;

/** Opens a directory of tables, creating it if it is missing. */
export async function connect(uri: string | ConnectOptions, more: Omit<ConnectOptions, "uri"> = {}): Promise<Connection> {
  driver ??= new NativeDriver();
  const options = typeof uri === "string" ? { ...more, uri } : uri;
  return connectWith(driver, options.uri, async (db) => {
    if (options.autoOptimize === false) await driver!.setAutoOptimize(db, false);
  }, embedHook, options);
}
