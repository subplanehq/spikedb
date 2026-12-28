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
  uri: string;
  autoOptimize?: boolean;
  storageOptions?: Record<string, string>;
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
