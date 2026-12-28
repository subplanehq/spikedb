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
  resolve(uri: string): string;
  connect(path: string, storageOptions?: Record<string, string>): Promise<bigint>;
  disconnect(db: bigint): Promise<void>;
  tableNames(db: bigint): Promise<string[]>;
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint>;
  replaceTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint>;
  openTable(db: bigint, name: string): Promise<bigint>;
  dropTable(db: bigint, name: string): Promise<void>;
  closeTable(table: bigint): Promise<void>;
  schema(table: bigint): Promise<Uint8Array>;
  add(table: bigint, arrow: Uint8Array): Promise<number>;
  delete(table: bigint, where: string): Promise<{ deleted: number; version: number }>;
  update(table: bigint, options: string, arrow: Uint8Array): Promise<Changes>;
  merge(table: bigint, options: string, arrow: Uint8Array): Promise<Changes>;
  changeColumns(table: bigint, options: string, arrow: Uint8Array): Promise<number>;
  count(table: bigint, where: string): Promise<number>;
  optimize(table: bigint): Promise<void>;
  version(table: bigint): Promise<number>;
  readonly history?: History;
  verify(table: bigint): Promise<void>;
  createIndex(table: bigint, options: string): Promise<void>;
  indexStats?(table: bigint, name: string): Promise<string>;
  setVerifyOnOpen?(db: bigint, on: boolean): Promise<void>;
  currentBranch?(table: bigint): Promise<string | null>;
  branches?(table: bigint): Promise<Record<string, { parent_branch: string | null; parent_version: number; manifest_size: number }>>;
  createBranch?(table: bigint, options: string): Promise<bigint>;
  checkoutBranch?(table: bigint, options: string): Promise<bigint>;
  deleteBranch?(table: bigint, name: string): Promise<void>;
  branchDiff?(table: bigint, branch: string): Promise<Record<string, unknown>>;
  branchCherryPick?(table: bigint, branch: string, dryRun: boolean): Promise<Record<string, unknown>>;
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array>;
}
