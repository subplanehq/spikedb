import type { Data } from "./data.js";
import type { Changes } from "./driver.js";
import { ArteryError } from "./errors.js";

export interface MergeResult {
  version: number;
  numUpdatedRows: number;
  numInsertedRows: number;
  numDeletedRows: number;
}

/**
 * Says what to do with rows that match and rows that do not; `execute` does it, all in one step. A row
 * matches if every column in `on` is equal. Nulls match nothing.
 */
export class MergeInsertBuilder {
  private readonly options: Record<string, unknown> = {};

  /** @internal */
  constructor(
    private readonly on: string[],
    private readonly run: (options: string, data: Data) => Promise<Changes>,
  ) {}

  /**
   * Replaces rows that match, except in columns the new rows lack. `where` limits which: it calls the stored
   * row `target` and the new one `source`, as in `"target.version < source.version"`.
   */
  whenMatchedUpdateAll(options?: { where?: string }): this {
    Object.assign(this.options, { update: true, update_where: options?.where });
    return this;
  }

  /** Adds new rows that match nothing in the table. */
  whenNotMatchedInsertAll(): this {
    this.options.insert = true;
    return this;
  }

  /** Deletes rows of the table that no new row matches, or those of them matching `where`. */
  whenNotMatchedBySourceDelete(options?: { where?: string }): this {
    Object.assign(this.options, { delete: true, delete_where: options?.where });
    return this;
  }

  async execute(data: Data): Promise<MergeResult> {
    if (this.on.length === 0) throw new ArteryError("Invalid", "mergeInsert needs at least one column to match rows by");
    if (Object.keys(this.options).length === 0) {
      throw new ArteryError("Invalid", "mergeInsert needs at least one of its when methods, or it changes nothing");
    }
    const { version, updated, inserted, deleted } = await this.run(JSON.stringify({ on: this.on, ...this.options }), data);
    return { version, numUpdatedRows: updated, numInsertedRows: inserted, numDeletedRows: deleted };
  }
}
