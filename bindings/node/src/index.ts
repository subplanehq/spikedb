import { type Connection, connectWith } from "./api/connection.js";
import { NativeDriver } from "./driver.js";

export * from "./api/index.js";

export interface ConnectOptions {
  /** The directory that holds the tables. */
  uri: string;
}

let driver: NativeDriver | undefined;

/** Opens a directory of tables, creating it if it is missing. */
export async function connect(uri: string | ConnectOptions): Promise<Connection> {
  driver ??= new NativeDriver();
  return connectWith(driver, typeof uri === "string" ? uri : uri.uri);
}
