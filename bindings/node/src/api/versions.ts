import { ArteryError } from "./errors.js";

/** One state of a table. Each write that changes something makes the next, and the first is 1. */
export interface Version {
  version: number;
  timestamp: number;
  metadata: Record<string, string>;
}

/** Each write answers the version that it made. */
export interface WriteResult {
  version: number;
}

export interface OptimizeOptions {
  cleanupOlderThan: Date;
}

const MICROS = 1000;

/** The part of the C ABI in `docs/abi.md` that is about old versions. */
export interface HistoryDriver {
  version(table: bigint): Promise<number>;
  versions(table: bigint): Promise<{ versions: [version: number, time: number][]; tags: Record<string, number> }>;
  openVersion(table: bigint, version: number): Promise<bigint>;
  restore(table: bigint, version: number): Promise<void>;
  tag(table: bigint, options: string): Promise<void>;
  clean(table: bigint, age: number): Promise<void>;
  optimizeOnly(table: bigint): Promise<void>;
}

/** What a `Table` does with old versions. Every `table` is the handle of the newest one. */
export class History {
  constructor(private readonly driver: HistoryDriver) {}

  async list(table: bigint): Promise<Version[]> {
    const { versions } = await this.driver.versions(table);
    return versions.map(([version, time]) => ({ version, timestamp: Math.floor(time / MICROS), metadata: {} }));
  }

  async open(table: bigint, version: number | string): Promise<bigint> {
    return this.driver.openVersion(table, await versionNamed(this.driver, table, version));
  }

  async restore(table: bigint, version: number | string | undefined, shown: bigint): Promise<void> {
    if (version === undefined && shown === table) throw new ArteryError("Invalid", "Check out a version before restore, or name one");
    const number = version === undefined ? await this.driver.version(shown) : await versionNamed(this.driver, table, version);
    await this.driver.restore(table, number);
  }

  async optimize(table: bigint, cleanupOlderThan: Date): Promise<void> {
    const before = cleanupOlderThan.getTime();
    if (Number.isNaN(before)) throw new ArteryError("Invalid", "cleanupOlderThan is not a valid date");
    const clean = () => this.driver.clean(table, Math.max(Date.now() - before, 0) * MICROS);
    await clean();
    await this.driver.optimizeOnly(table);
    await clean();
  }

  tags(handles: () => { latest: bigint; shown: bigint }): Tags {
    return new Tags(this.driver, handles);
  }
}

/** Names for versions, from `Table.tags`. A version with a name is never cleaned up. */
export class Tags {
  constructor(
    private readonly driver: HistoryDriver,
    private readonly handles: () => { latest: bigint; shown: bigint },
  ) {}

  async list(): Promise<Record<string, { version: number }>> {
    const { tags } = await this.driver.versions(this.handles().latest);
    return Object.fromEntries(Object.entries(tags).map(([name, version]) => [name, { version }]));
  }

  async getVersion(tag: string): Promise<number> {
    return versionNamed(this.driver, this.handles().latest, tag);
  }

  async create(tag: string, version?: number | null): Promise<void> {
    const { latest, shown } = this.handles();
    await this.driver.tag(latest, JSON.stringify({ tag, version: version ?? (await this.driver.version(shown)) }));
  }

  async update(tag: string, version: number): Promise<void> {
    await this.driver.tag(this.handles().latest, JSON.stringify({ tag, version, move: true }));
  }

  async delete(tag: string): Promise<void> {
    await this.driver.tag(this.handles().latest, JSON.stringify({ tag }));
  }
}

async function versionNamed(driver: HistoryDriver, table: bigint, version: number | string): Promise<number> {
  if (typeof version === "number") {
    if (!Number.isSafeInteger(version) || version < 0) throw new ArteryError("Invalid", `${version} is not a version`);
    return version;
  }
  const { tags } = await driver.versions(table);
  if (!Object.hasOwn(tags, version)) throw new ArteryError("NotFound", `There is no version called '${version}'`);
  return tags[version]!;
}
