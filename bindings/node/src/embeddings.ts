import type { DataType, Field, Schema, Table as ArrowTable } from "apache-arrow";
import { createRequire } from "node:module";
import { ArteryError } from "./api/errors.js";
import type { ColumnField } from "./api/ipc.js";
import type { EmbedHook } from "./api/table.js";

/** Vector field metadata key storing the JSON config of a table's embedding function. */
export const EMBEDDING_METADATA_KEY = "artery.embedding_function";

export interface EmbeddingFunctionMetadata {
  name: string;
  sourceColumn: string;
  vectorColumn: string;
  options?: unknown;
}

export interface VectorFieldOptions {
  datatype?: DataType;
  dims?: number;
  nullable?: boolean;
}

export interface EmbeddingFieldSpec {
  /** @internal */
  readonly __arteryEmbedding: "source" | "vector";
  /** @internal */
  readonly fn: EmbeddingFunction<any, any>;
  /** @internal */
  readonly type?: DataType;
  /** @internal */
  readonly dims?: number;
  /** @internal */
  readonly nullable?: boolean;
}

const require = createRequire(import.meta.url);

function loadArrow(): typeof import("apache-arrow") {
  try {
    return require("apache-arrow") as typeof import("apache-arrow");
  } catch (cause) {
    throw Object.assign(new ArteryError("Unsupported", "Needs apache-arrow"), { cause });
  }
}

/**
 * Computes vector embeddings for source text on ingest and query strings on search.
 * Subclasses should implement `ndims()` and either `computeSourceEmbeddings` (and optionally
 * `computeQueryEmbeddings`) or `embed`.
 */
export abstract class EmbeddingFunction<T = string, K = Record<string, unknown>> {
  /** @internal */
  __name?: string;
  readonly options: K;

  constructor(options?: K) {
    this.options = (options ?? {}) as K;
  }

  abstract ndims(): number | undefined;

  embeddingDataType(): DataType {
    return new (loadArrow().Float32)();
  }

  embed?(data: T[]): Promise<number[][] | Float32Array[]>;

  async computeSourceEmbeddings(data: T[]): Promise<number[][] | Float32Array[]> {
    if (typeof this.embed === "function") return this.embed(data);
    throw new ArteryError("Unsupported", "EmbeddingFunction must implement computeSourceEmbeddings or embed");
  }

  async computeQueryEmbeddings(data: T): Promise<number[] | Float32Array> {
    const [vec] = await this.computeSourceEmbeddings([data]);
    if (!vec) throw new ArteryError("Invalid", "Embedding function returned no vector");
    return vec;
  }

  sourceField(datatype?: DataType): EmbeddingFieldSpec {
    return { __arteryEmbedding: "source", fn: this, type: datatype };
  }

  vectorField(datatype?: DataType | VectorFieldOptions): EmbeddingFieldSpec {
    if (datatype && typeof datatype === "object" && !("typeId" in datatype)) {
      return {
        __arteryEmbedding: "vector",
        fn: this,
        type: datatype.datatype,
        dims: datatype.dims,
        nullable: datatype.nullable,
      };
    }
    return { __arteryEmbedding: "vector", fn: this, type: datatype };
  }

  toJSON(): K {
    return this.options;
  }
}

export type EmbeddingFunctionConstructor<T = any, K = any> = new (options?: K) => EmbeddingFunction<T, K>;

class FunctionFactory<T = any, K = any> {
  constructor(
    readonly name: string,
    readonly ctor: EmbeddingFunctionConstructor<T, K>,
  ) {}

  create(options?: K): EmbeddingFunction<T, K> {
    const fn = new this.ctor(options);
    fn.__name = this.name;
    return fn;
  }
}

/** Registry mapping persistent embedding function names to constructors. */
export class EmbeddingFunctionRegistry {
  private readonly items = new Map<string, FunctionFactory>();

  register(name?: string): <C extends EmbeddingFunctionConstructor>(ctor: C, context?: unknown) => C {
    return (ctor) => {
      const key = name ?? ctor.name;
      if (!key) throw new ArteryError("Invalid", "Embedding function must have a name");
      this.items.set(key, new FunctionFactory(key, ctor));
      return ctor;
    };
  }

  get<T extends EmbeddingFunction<any, any> = EmbeddingFunction>(name: string): { create(options?: any): T } | undefined {
    return this.items.get(name) as { create(options?: any): T } | undefined;
  }

  reset(): void {
    this.items.clear();
  }

  functionToConfig(fn: EmbeddingFunction<any, any>, sourceColumn: string, vectorColumn: string): string {
    const name = fn.__name ?? this.findName(fn);
    if (!name) throw new ArteryError("Invalid", "Embedding function is not registered; call register(name) first");
    const meta: EmbeddingFunctionMetadata = {
      name,
      sourceColumn,
      vectorColumn,
      options: fn.toJSON?.() ?? fn.options ?? {},
    };
    return JSON.stringify(meta);
  }

  parseConfig(raw: string): EmbeddingFunctionMetadata & { fn: EmbeddingFunction<any, any> } {
    const parsed = JSON.parse(raw) as Partial<EmbeddingFunctionMetadata>;
    if (!parsed.name || !parsed.sourceColumn || !parsed.vectorColumn) {
      throw new ArteryError("Invalid", `Invalid ${EMBEDDING_METADATA_KEY} metadata`);
    }
    const factory = this.get(parsed.name);
    if (!factory) {
      throw new ArteryError("NotFound", `Embedding function '${parsed.name}' is not registered`);
    }
    return {
      name: parsed.name,
      sourceColumn: parsed.sourceColumn,
      vectorColumn: parsed.vectorColumn,
      options: parsed.options,
      fn: factory.create(parsed.options),
    };
  }

  private findName(fn: EmbeddingFunction<any, any>): string | undefined {
    for (const [name, factory] of this.items) {
      if (factory.ctor === fn.constructor) return name;
    }
    return undefined;
  }
}

const defaultRegistry = new EmbeddingFunctionRegistry();

/** Returns the global embedding function registry. */
export function getRegistry(): EmbeddingFunctionRegistry {
  return defaultRegistry;
}

/** Decorator/wrapper registering an `EmbeddingFunction` subclass in the global registry. */
export function register(name?: string): <C extends EmbeddingFunctionConstructor>(ctor: C, context?: unknown) => C {
  return defaultRegistry.register(name);
}

function isSpec(value: unknown): value is EmbeddingFieldSpec {
  return typeof value === "object" && value !== null && "__arteryEmbedding" in value;
}

function isField(value: unknown): value is Field {
  return typeof value === "object" && value !== null && "name" in value && "type" in value;
}

/**
 * Builds an Arrow `Schema` with `"artery.embedding_function"` metadata attached to each vector
 * field created via `fn.vectorField(...)` and paired with its `fn.sourceField(...)`.
 */
export function LanceSchema(fields: Record<string, DataType | Field | EmbeddingFieldSpec>): Schema {
  const arrow = loadArrow();
  const pairs = new Map<EmbeddingFunction<any, any>, { sources: string[]; vectors: string[] }>();
  for (const [name, def] of Object.entries(fields)) {
    if (!isSpec(def)) continue;
    let group = pairs.get(def.fn);
    if (!group) pairs.set(def.fn, (group = { sources: [], vectors: [] }));
    (def.__arteryEmbedding === "source" ? group.sources : group.vectors).push(name);
  }

  const arrowFields = Object.entries(fields).map(([name, def]) => {
    if (isField(def)) return def.name === name ? def : new arrow.Field(name, def.type, def.nullable, def.metadata);
    if (!isSpec(def)) return new arrow.Field(name, def, true);
    if (def.__arteryEmbedding === "source") {
      return new arrow.Field(name, def.type ?? new arrow.Utf8(), def.nullable ?? true);
    }
    const group = pairs.get(def.fn)!;
    if (group.sources.length === 0) {
      throw new ArteryError("Invalid", `vectorField '${name}' has no matching sourceField`);
    }
    if (group.sources.length > 1) {
      throw new ArteryError("Invalid", `Multiple sourceFields for embedding function on '${name}'`);
    }
    const sourceColumn = group.sources[0]!;
    let type = def.type;
    if (!type || (type as { typeId?: number }).typeId !== 16) {
      const dims = def.dims ?? def.fn.ndims();
      if (!dims || dims <= 0) {
        throw new ArteryError("Invalid", `Embedding function must define ndims() for vectorField '${name}'`);
      }
      const itemType = type ?? def.fn.embeddingDataType();
      type = new arrow.FixedSizeList(dims, new arrow.Field("item", itemType, true));
    }
    const meta = new Map([[EMBEDDING_METADATA_KEY, defaultRegistry.functionToConfig(def.fn, sourceColumn, name)]]);
    return new arrow.Field(name, type, def.nullable ?? true, meta);
  });
  return new arrow.Schema(arrowFields);
}

function isArrowTable(data: unknown): data is ArrowTable {
  return typeof data === "object" && data !== null && "schema" in data && "batches" in data;
}

function embeddingFields(fields: ColumnField[]): { column: string; raw: string; dim?: number }[] {
  const out: { column: string; raw: string; dim?: number }[] = [];
  for (const field of fields) {
    const raw = field.metadata.get(EMBEDDING_METADATA_KEY);
    if (raw !== undefined) out.push({ column: field.name, raw, dim: field.kind.type === "vector" ? field.kind.dim : undefined });
  }
  return out;
}

async function fillArrow(
  table: ArrowTable,
  configs: { column: string; raw: string; dim?: number }[],
): Promise<ArrowTable> {
  let out: ArrowTable = table;
  for (const { column, raw, dim: fieldDim } of configs) {
    if (out.schema.fields.some((f) => f.name === column)) continue;
    const cfg = defaultRegistry.parseConfig(raw);
    const source = out.getChild(cfg.sourceColumn);
    if (!source) continue;
    const indices: number[] = [];
    const values: unknown[] = [];
    for (let i = 0; i < out.numRows; i++) {
      const v = source.get(i);
      if (v !== null && v !== undefined) {
        indices.push(i);
        values.push(v);
      }
    }
    if (indices.length === 0) continue;
    const vecs = await cfg.fn.computeSourceEmbeddings(values);
    if (vecs.length !== indices.length) {
      throw new ArteryError("Invalid", `Expected ${indices.length} embeddings, got ${vecs.length}`);
    }
    const dim = fieldDim ?? vecs[0]?.length ?? cfg.fn.ndims();
    if (!dim || dim <= 0) throw new ArteryError("Invalid", `Cannot determine embedding dimension for '${column}'`);
    const arrow = loadArrow();
    const flat = new Float32Array(out.numRows * dim);
    const hasNulls = indices.length < out.numRows;
    const bitmap = hasNulls ? new Uint8Array((out.numRows + 7) >> 3) : undefined;
    for (let j = 0; j < indices.length; j++) {
      const row = indices[j]!;
      const vec = vecs[j]!;
      if (vec.length !== dim) throw new ArteryError("Dimension", `${column}[${row}]: expected ${dim}, got ${vec.length}`);
      flat.set(vec, row * dim);
      if (bitmap) bitmap[row >> 3]! |= 1 << (row & 7);
    }
    const child = arrow.makeData({ type: new arrow.Float32(), data: flat });
    const listType = new arrow.FixedSizeList(dim, new arrow.Field("item", new arrow.Float32(), true));
    const listData = arrow.makeData({
      type: listType,
      length: out.numRows,
      nullCount: out.numRows - indices.length,
      nullBitmap: bitmap,
      child,
    });
    const extra = new arrow.Table({ [column]: arrow.makeVector(listData) });
    out = out.assign(extra);
  }
  return out;
}

/** @internal Hook wired into `Connection` and `Table` by `bindings/node/src/index.ts`. */
export const embedHook: EmbedHook = {
  fill(data, fields) {
    const configs = embeddingFields(fields);
    if (configs.length === 0) return data;
    if (isArrowTable(data)) return fillArrow(data, configs);
    if (!Array.isArray(data) || data.length === 0) return data;
    const jobs: { column: string; indices: number[]; inputs: unknown[]; cfg: EmbeddingFunctionMetadata & { fn: EmbeddingFunction<any, any> } }[] = [];
    for (const { column, raw } of configs) {
      const missing: number[] = [];
      for (let i = 0; i < data.length; i++) {
        const row = data[i];
        if (!row || typeof row !== "object" || Array.isArray(row)) continue;
        if (row[column] === undefined) missing.push(i);
      }
      if (missing.length === 0) continue;
      const cfg = defaultRegistry.parseConfig(raw);
      const indices: number[] = [];
      const inputs: unknown[] = [];
      for (const i of missing) {
        const src = data[i]![cfg.sourceColumn];
        if (src !== undefined && src !== null) {
          indices.push(i);
          inputs.push(src);
        }
      }
      if (inputs.length > 0) jobs.push({ column, indices, inputs, cfg });
    }
    if (jobs.length === 0) return data;
    return (async () => {
      const out = data.slice();
      for (const { column, indices, inputs, cfg } of jobs) {
        const vecs = await cfg.fn.computeSourceEmbeddings(inputs);
        if (vecs.length !== indices.length) {
          throw new ArteryError("Invalid", `Expected ${indices.length} embeddings, got ${vecs.length}`);
        }
        for (let j = 0; j < indices.length; j++) {
          const idx = indices[j]!;
          out[idx] = { ...out[idx]!, [column]: vecs[j]! };
        }
      }
      return out;
    })();
  },

  query(text, fields) {
    const [found] = embeddingFields(fields);
    if (!found) return null;
    const vector = Promise.resolve()
      .then(() => defaultRegistry.parseConfig(found.raw).fn.computeQueryEmbeddings(text))
      .then((v) => (v instanceof Float32Array ? v : new Float32Array(v)));
    return { column: found.column, vector };
  },
};
