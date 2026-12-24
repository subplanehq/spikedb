import { ArteryError } from "./errors.js";

/** One state of a table. Each write that changes something makes the next, and the first is 1. */
export interface Version {
  version: number;
  /** When it was made, as `Date.now()` has it. */
  timestamp: number;
  metadata: Record<string, string>;
}

/** Each write answers the version that it made. */
export interface WriteResult {
  version: number;
}

export interface OptimizeOptions {
  /** Old versions made before this go, instead of those that are 7 days old. */
  cleanupOlderThan: Date;
}

const MICROS = 1000;

/** The part of the C ABI in `docs/abi.md` that is about old versions. */
export interface HistoryDriver {
  version(table: bigint): Promise<number>;
  /** The versions oldest first, with the time each was made in microseconds. */
  versions(table: bigint): Promise<{ versions: [version: number, time: number][]; tags: Record<string, number> }>;
  openVersion(table: bigint, version: number): Promise<bigint>;
  restore(table: bigint, version: number): Promise<void>;
  /** `options` is JSON. */
  tag(table: bigint, options: string): Promise<void>;
  /** Removes the versions older than `age` microseconds. */
  clean(table: bigint, age: number): Promise<void>;
  /** `optimize`, but it leaves old versions alone. */
  optimizeOnly(table: bigint): Promise<void>;
}

/** What a `Table` does with old versions. Every `table` is the handle of the newest one. */
export class History {
  constructor(private readonly driver: HistoryDriver) {}

  async list(table: bigint): Promise<Version[]> {
    const { versions } = await this.driver.versions(table);
    return versions.map(([version, time]) => ({ version, timestamp: Math.floor(time / MICROS), metadata: {} }));
  }

  /** Opens a version, which can only be read. */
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
    // First, so that it frees space before the rest needs any.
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
  /** @internal */
  constructor(
    private readonly driver: HistoryDriver,
    /** The handles of the newest version and of the one the table shows. */
    private readonly handles: () => { latest: bigint; shown: bigint },
  ) {}

  /** Every tag and its version. */
  async list(): Promise<Record<string, { version: number }>> {
    const { tags } = await this.driver.versions(this.handles().latest);
    return Object.fromEntries(Object.entries(tags).map(([name, version]) => [name, { version }]));
  }

  async getVersion(tag: string): Promise<number> {
    return versionNamed(this.driver, this.handles().latest, tag);
  }

  /** Names `version`, or the one that the table shows. Fails if the name is taken. */
  async create(tag: string, version?: number | null): Promise<void> {
    const { latest, shown } = this.handles();
    await this.driver.tag(latest, JSON.stringify({ tag, version: version ?? (await this.driver.version(shown)) }));
  }

  /** Moves a tag to another version. */
  async update(tag: string, version: number): Promise<void> {
    await this.driver.tag(this.handles().latest, JSON.stringify({ tag, version, move: true }));
  }

  async delete(tag: string): Promise<void> {
    await this.driver.tag(this.handles().latest, JSON.stringify({ tag }));
  }
}

/** The version a number or a tag stands for. */
async function versionNamed(driver: HistoryDriver, table: bigint, version: number | string): Promise<number> {
  if (typeof version === "number") {
    if (!Number.isSafeInteger(version) || version < 0) throw new ArteryError("Invalid", `${version} is not a version`);
    return version;
  }
  const { tags } = await driver.versions(table);
  if (!Object.hasOwn(tags, version)) throw new ArteryError("NotFound", `There is no version called '${version}'`);
  return tags[version]!;
}
