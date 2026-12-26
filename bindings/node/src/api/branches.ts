import type { Driver } from "./driver.js";
import { ArteryError } from "./errors.js";
import { Shared, Table } from "./table.js";
import { Branches, type BranchDiff, type BranchMetadata, type CherryPickResult, type CreateBranchOptions } from "./table.js";

interface Internals {
  driver: Driver;
  readonly name: string;
  readonly shared: Shared;
  embed?: unknown;
}

function internalsOf(table: Table): Internals {
  return table as unknown as Internals;
}

function driverFor(table: Table): Driver {
  const d = internalsOf(table).driver;
  if (!d.branches || !d.createBranch || !d.checkoutBranch || !d.deleteBranch || !d.branchDiff || !d.branchCherryPick) {
    throw new ArteryError("Unsupported", "Branches are not supported here");
  }
  return d;
}

const branchesOf = new WeakMap<Table, string | null>();
const tablesOf = new WeakMap<Branches, Table>();

function tableOf(b: Branches): Table {
  return tablesOf.get(b)!;
}

async function wrapBranch(table: Table, branch: string | null, handle: bigint): Promise<Table> {
  const t = internalsOf(table);
  const shared = new Shared(t.driver, handle, () => {});
  try {
    await shared.load();
  } catch (error) {
    await shared.close().catch(() => {});
    throw error;
  }
  const made = new Table(t.name, t.driver, shared, undefined, t.embed as never);
  branchesOf.set(made, branch);
  return made;
}

Object.assign(Branches.prototype, {
  async list(this: Branches): Promise<Record<string, BranchMetadata>> {
    const d = driverFor(tableOf(this));
    const raw = await d.branches!(internalsOf(tableOf(this)).shared.handle);
    const out: Record<string, BranchMetadata> = {};
    for (const [name, b] of Object.entries(raw)) {
      const meta: BranchMetadata = { parentVersion: b.parent_version, manifestSize: b.manifest_size };
      if (b.parent_branch !== null && b.parent_branch !== undefined) meta.parentBranch = b.parent_branch;
      out[name] = meta;
    }
    return out;
  },

  async create(
    this: Branches,
    name: string,
    fromRefOrOptions?: string | CreateBranchOptions,
    fromVersion?: number,
  ): Promise<Table> {
    let fromRef: string | undefined;
    let version: number | undefined = fromVersion;
    let fromTag: string | undefined;
    if (typeof fromRefOrOptions === "object" && fromRefOrOptions !== null) {
      fromRef = fromRefOrOptions.fromRef;
      version = fromRefOrOptions.fromVersion ?? fromVersion;
      fromTag = fromRefOrOptions.fromTag;
      if (typeof fromTag !== "string") throw new ArteryError("Invalid", "branch source options must include fromTag");
    } else {
      fromRef = fromRefOrOptions;
    }
    if (fromTag !== undefined && (fromRef !== undefined || version !== undefined)) {
      throw new ArteryError("Invalid", "fromTag cannot be combined with fromRef or fromVersion; pass only one source");
    }
    if (fromRef === "main") fromRef = undefined;
    const d = driverFor(tableOf(this));
    const options: Record<string, unknown> = { name };
    if (fromRef !== undefined) options.from_ref = fromRef;
    if (version !== undefined) options.from_version = version;
    if (fromTag !== undefined) options.from_tag = fromTag;
    const handle = await d.createBranch!(internalsOf(tableOf(this)).shared.handle, JSON.stringify(options));
    return wrapBranch(tableOf(this), name, handle);
  },

  async checkout(this: Branches, name: string, version?: number): Promise<Table> {
    const d = driverFor(tableOf(this));
    const options: Record<string, unknown> = { name };
    if (version !== undefined) options.version = version;
    const handle = await d.checkoutBranch!(internalsOf(tableOf(this)).shared.handle, JSON.stringify(options));
    return wrapBranch(tableOf(this), name === "main" ? null : name, handle);
  },

  async delete(this: Branches, name: string): Promise<void> {
    await driverFor(tableOf(this)).deleteBranch!(internalsOf(tableOf(this)).shared.handle, name);
  },

  async diff(this: Branches, fromBranch: string): Promise<BranchDiff> {
    const raw = await driverFor(tableOf(this)).branchDiff!(internalsOf(tableOf(this)).shared.handle, fromBranch);
    return {
      branch: raw.branch as string,
      parentBranch: (raw.parent_branch as string | null) ?? null,
      baseVersion: raw.base_version as number,
      branchVersion: raw.branch_version as number,
      mainVersion: raw.main_version as number,
      schemaChanged: raw.schema_changed as boolean,
      rowsAdded: raw.rows_added as number,
      rowsDeleted: raw.rows_deleted as number,
      conflict: raw.conflict as boolean,
      reason: (raw.reason as string | null) ?? null,
    };
  },

  async cherryPick(this: Branches, fromBranch: string, dryRun = false): Promise<CherryPickResult> {
    const raw = await driverFor(tableOf(this)).branchCherryPick!(internalsOf(tableOf(this)).shared.handle, fromBranch, dryRun);
    return {
      status: raw.status as string,
      reason: (raw.reason as string | null) ?? null,
      branch: raw.branch as string,
      parentBranch: (raw.parent_branch as string | null) ?? null,
      baseVersion: raw.base_version as number,
      branchVersion: raw.branch_version as number,
      mainVersion: raw.main_version as number,
      version: raw.version as number,
      schemaChanged: raw.schema_changed as boolean,
      rowsAdded: raw.rows_added as number,
      rowsDeleted: raw.rows_deleted as number,
      rowsUpdated: raw.rows_updated as number,
      conflict: raw.conflict as boolean,
    };
  },
});

Object.assign(Table.prototype, {
  async branches(this: Table): Promise<Branches> {
    (this as unknown as { live(): void }).live();
    const branches = new Branches();
    tablesOf.set(branches, this);
    return branches;
  },
});

Object.assign(Table.prototype, {
  currentBranch(this: Table): string | null {
    return branchesOf.get(this) ?? null;
  },
});
