import type { History } from "./versions.js";

/** How many rows a call changed, and the version it made. `update` answers only the first count. */
export interface Changes {
  version: number;
  updated: number;
  inserted: number;
  deleted: number;
}

/** The C ABI in `docs/abi.md`, one method a function. Node and WebAssembly each implement it. */
export interface Driver {
  /** The one spelling of `uri` that identifies a database, or a failure if this driver cannot open it. */
  resolve(uri: string): string;
  connect(path: string, storageOptions?: Record<string, string>): Promise<bigint>;
  disconnect(db: bigint): Promise<void>;
  tableNames(db: bigint): Promise<string[]>;
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint>;
  /** `createTable`, but in place of the table of that name, if there is one. */
  replaceTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint>;
  openTable(db: bigint, name: string): Promise<bigint>;
  dropTable(db: bigint, name: string): Promise<void>;
  closeTable(table: bigint): Promise<void>;
  schema(table: bigint): Promise<Uint8Array>;
  /** Answers the version made, as `changeColumns` does. */
  add(table: bigint, arrow: Uint8Array): Promise<number>;
  delete(table: bigint, where: string): Promise<{ deleted: number; version: number }>;
  /** `options` is the JSON from `docs/abi.md`, and `arrow` one row with the new values. */
  update(table: bigint, options: string, arrow: Uint8Array): Promise<Changes>;
  merge(table: bigint, options: string, arrow: Uint8Array): Promise<Changes>;
  /** `options` is the JSON from `docs/abi.md`, and `arrow` has fields only. Either may be empty. */
  changeColumns(table: bigint, options: string, arrow: Uint8Array): Promise<number>;
  count(table: bigint, where: string): Promise<number>;
  optimize(table: bigint): Promise<void>;
  version(table: bigint): Promise<number>;
  /** Where old versions are kept. A browser has none, and leaves the code for them out. */
  readonly history?: History;
  verify(table: bigint): Promise<void>;
  createIndex(table: bigint, options: string): Promise<void>;
  indexStats?(table: bigint, name: string): Promise<string>;
  setVerifyOnOpen?(db: bigint, on: boolean): Promise<void>;
  /** Table branches. Absent where the engine does not build them, as in WebAssembly. */
  currentBranch?(table: bigint): Promise<string | null>;
  branches?(table: bigint): Promise<Record<string, { parent_branch: string | null; parent_version: number; manifest_size: number }>>;
  createBranch?(table: bigint, options: string): Promise<bigint>;
  checkoutBranch?(table: bigint, options: string): Promise<bigint>;
  deleteBranch?(table: bigint, name: string): Promise<void>;
  branchDiff?(table: bigint, branch: string): Promise<Record<string, unknown>>;
  branchCherryPick?(table: bigint, branch: string, dryRun: boolean): Promise<Record<string, unknown>>;
  /** `query` is the JSON from `docs/abi.md`, without its vector. */
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array>;
}
