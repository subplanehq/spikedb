import type { Driver } from "./driver.js";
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

export const MICROS = 1000;

/** Names for versions, from `Table.tags`. A version with a name is never cleaned up. */
export class Tags {
  /** @internal */
  constructor(
    private readonly driver: Driver,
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
export async function versionNamed(driver: Driver, table: bigint, version: number | string): Promise<number> {
  if (typeof version === "number") {
    if (!Number.isSafeInteger(version) || version < 0) throw new ArteryError("Invalid", `${version} is not a version`);
    return version;
  }
  const { tags } = await driver.versions(table);
  if (!Object.hasOwn(tags, version)) throw new ArteryError("NotFound", `There is no version called '${version}'`);
  return tags[version]!;
}
