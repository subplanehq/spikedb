/** How many rows a call changed. `update` answers only the first. */
export interface Changes {
  updated: number;
  inserted: number;
  deleted: number;
}

/** The C ABI in `docs/abi.md`, one method a function. Node and WebAssembly each implement it. */
export interface Driver {
  /** The one spelling of `uri` that identifies a database, or a failure if this driver cannot open it. */
  resolve(uri: string): string;
  connect(path: string): Promise<bigint>;
  disconnect(db: bigint): Promise<void>;
  tableNames(db: bigint): Promise<string[]>;
  createTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint>;
  /** `createTable`, but in place of the table of that name, if there is one. */
  replaceTable(db: bigint, name: string, arrow: Uint8Array): Promise<bigint>;
  openTable(db: bigint, name: string): Promise<bigint>;
  dropTable(db: bigint, name: string): Promise<void>;
  closeTable(table: bigint): Promise<void>;
  schema(table: bigint): Promise<Uint8Array>;
  add(table: bigint, arrow: Uint8Array): Promise<void>;
  delete(table: bigint, where: string): Promise<number>;
  /** `options` is the JSON from `docs/abi.md`, and `arrow` one row with the new values. */
  update(table: bigint, options: string, arrow: Uint8Array): Promise<Changes>;
  merge(table: bigint, options: string, arrow: Uint8Array): Promise<Changes>;
  /** `options` is the JSON from `docs/abi.md`, and `arrow` has fields only. Either may be empty. */
  changeColumns(table: bigint, options: string, arrow: Uint8Array): Promise<void>;
  count(table: bigint, where: string): Promise<number>;
  optimize(table: bigint): Promise<void>;
  verify(table: bigint): Promise<void>;
  createIndex(table: bigint, options: string): Promise<void>;
  /** `query` is the JSON from `docs/abi.md`, without its vector. */
  search(table: bigint, query: string, vector: Float32Array | null): Promise<Uint8Array>;
}
