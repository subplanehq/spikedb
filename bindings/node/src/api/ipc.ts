import { ArteryError } from "./errors.js";
import { Builder, Reader, type Ref } from "./flat.js";

/**
 * What a column holds. A table's columns are the first five; `f32` and `u64` appear only in results,
 * as scores and row ids.
 */
export type Kind =
  | { type: "bool" | "int" | "float" | "text" | "f32" | "u64" }
  | { type: "vector"; dim: number };

export interface ColumnField {
  name: string;
  kind: Kind;
  nullable: boolean;
  metadata: Map<string, string>;
}

/** One column laid out as Arrow lays it out. */
export interface Column {
  /** Bits for `bool`, UTF-8 for `text`, otherwise one element a value. */
  values: Uint8Array | BigInt64Array | BigUint64Array | Float64Array | Float32Array;
  /** Where each text ends, after a leading 0. */
  offsets?: Int32Array;
  /** A bit a row, set where there is a value. Absent when there are no nulls. */
  valid?: Uint8Array;
}

export interface Batch {
  rows: number;
  columns: Column[];
}

export interface Rows {
  fields: ColumnField[];
  batches: Batch[];
}

export function bit(bits: Uint8Array, at: number): boolean {
  return ((bits[at >> 3]! >> (at & 7)) & 1) === 1;
}

const SCHEMA = 1;
const BATCH = 3;
const METADATA_V5 = 4;
const INT = 2;
const FLOAT = 3;
const UTF8 = 5;
const BOOL = 6;
const FIXED_SIZE_LIST = 16;

const pad8 = (n: number): number => (n + 7) & ~7;

/** An Arrow IPC stream holding `rows`. */
export function encode({ fields, batches }: Rows): Uint8Array {
  const parts: Uint8Array[] = [message(SCHEMA, (b) => schema(b, fields), 0)];
  for (const batch of batches) {
    const { nodes, buffers, bodies, length } = layout(fields, batch);
    const header = (b: Builder): Ref => {
      const nodesAt = b.pairs(nodes);
      const buffersAt = b.pairs(buffers);
      return b.table([b.i64(batch.rows), b.ref(nodesAt), b.ref(buffersAt)]);
    };
    parts.push(message(BATCH, header, length), ...bodies);
  }
  parts.push(new Uint8Array([255, 255, 255, 255, 0, 0, 0, 0]));

  const out = new Uint8Array(parts.reduce((n, part) => n + pad8(part.length), 0));
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += pad8(part.length);
  }
  return out;
}

/** The bytes of each buffer in `batch`, where they go, and the null count of each node. */
function layout(fields: ColumnField[], batch: Batch) {
  const nodes: [number, number][] = [];
  const buffers: [number, number][] = [];
  const bodies: Uint8Array[] = [];
  let length = 0;
  const push = (data?: ArrayBufferView): void => {
    const bytes = data ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength) : new Uint8Array(0);
    buffers.push([length, bytes.length]);
    bodies.push(bytes);
    length += pad8(bytes.length);
  };
  batch.columns.forEach((column, i) => {
    const kind = fields[i]!.kind;
    let nulls = 0;
    if (column.valid) for (let row = 0; row < batch.rows; row++) if (!bit(column.valid, row)) nulls++;
    nodes.push([batch.rows, nulls]);
    push(nulls > 0 ? column.valid : undefined);
    if (kind.type === "vector") {
      nodes.push([batch.rows * kind.dim, 0]);
      push();
    }
    if (column.offsets) push(column.offsets);
    push(column.values);
  });
  return { nodes, buffers, bodies, length };
}

/** A framed message: a marker, the header's length, and the header padded to 8 bytes. */
function message(type: number, header: (b: Builder) => Ref, bodyLength: number): Uint8Array {
  const b = new Builder();
  const at = header(b);
  const flat = b.finish(b.table([b.i16(METADATA_V5), b.i8(type), b.ref(at), b.i64(bodyLength)]));
  const out = new Uint8Array(8 + pad8(flat.length));
  const view = new DataView(out.buffer);
  view.setInt32(0, -1, true);
  view.setInt32(4, out.length - 8, true);
  out.set(flat, 8);
  return out;
}

function schema(b: Builder, fields: ColumnField[]): Ref {
  const refs = fields.map((f) => fieldRef(b, f.name, f.kind, f.nullable, f.metadata));
  const all = b.refs(refs);
  return b.table([b.i16(0), b.ref(all)]);
}

function fieldRef(b: Builder, name: string, kind: Kind, nullable: boolean, metadata: Map<string, string>): Ref {
  const nameAt = b.string(name);
  const child = kind.type === "vector" ? [fieldRef(b, "item", { type: "f32" }, true, new Map())] : [];
  const children = b.refs(child);
  const pairs = [...metadata].map(([key, value]) => {
    const k = b.string(key);
    const v = b.string(value);
    return b.table([b.ref(k), b.ref(v)]);
  });
  const extra = pairs.length > 0 ? b.ref(b.refs(pairs)) : undefined;
  const [tag, type] = typeRef(b, kind);
  return b.table([b.ref(nameAt), b.i8(nullable ? 1 : 0), b.i8(tag), b.ref(type), undefined, b.ref(children), extra]);
}

function typeRef(b: Builder, kind: Kind): [number, Ref] {
  switch (kind.type) {
    case "bool": return [BOOL, b.table([])];
    case "text": return [UTF8, b.table([])];
    case "int": return [INT, b.table([b.i32(64), b.i8(1)])];
    case "u64": return [INT, b.table([b.i32(64), b.i8(0)])];
    case "float": return [FLOAT, b.table([b.i16(2)])];
    case "f32": return [FLOAT, b.table([b.i16(1)])];
    case "vector": return [FIXED_SIZE_LIST, b.table([b.i32(kind.dim)])];
  }
}

/** Reads a stream the engine wrote. The columns point into `bytes` wherever alignment allows. */
export function decode(bytes: Uint8Array): Rows {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const out: Rows = { fields: [], batches: [] };
  let at = 0;
  while (at + 8 <= bytes.length) {
    const length = view.getInt32(at + 4, true);
    if (view.getInt32(at, true) !== -1) throw new ArteryError("Corrupt", "the engine returned a damaged result");
    if (length === 0) break;
    const head = Reader.root(view, at + 8);
    const body = at + 8 + length;
    const inner = head.table(2)!;
    if (head.i8(1) === SCHEMA) out.fields = inner.tables(1).map(readField);
    else if (head.i8(1) === BATCH) out.batches.push(readBatch(out.fields, inner, bytes, body));
    at = body + pad8(head.i64(3));
  }
  return out;
}

function readField(f: Reader): ColumnField {
  const metadata = new Map(f.tables(6).map((pair) => [pair.string(0), pair.string(1)]));
  return { name: f.string(0), kind: readKind(f), nullable: f.i8(1) !== 0, metadata };
}

function readKind(f: Reader): Kind {
  const type = f.table(3)!;
  switch (f.i8(2)) {
    case BOOL: return { type: "bool" };
    case UTF8: return { type: "text" };
    case INT: if (type.i32(0) === 64) return { type: type.i8(1) !== 0 ? "int" : "u64" }; break;
    case FLOAT: if (type.i16(0) !== 0) return { type: type.i16(0) === 2 ? "float" : "f32" }; break;
    case FIXED_SIZE_LIST: return { type: "vector", dim: type.i32(0) };
  }
  throw new ArteryError("Unsupported", `the engine returned a type this package does not know in '${f.string(0)}'`);
}

function readBatch(fields: ColumnField[], head: Reader, bytes: Uint8Array, body: number): Batch {
  const rows = head.i64(0);
  const buffers = head.pairs(2);
  let next = 0;
  const take = (): Uint8Array => {
    const [offset, length] = buffers[next++]!;
    return bytes.subarray(body + offset, body + offset + length);
  };
  const columns = fields.map(({ kind }): Column => {
    const bits = take();
    const valid = bits.length > 0 ? { valid: bits } : {};
    switch (kind.type) {
      case "bool": return { values: take(), ...valid };
      case "int": return { values: typed(BigInt64Array, take(), rows), ...valid };
      case "u64": return { values: typed(BigUint64Array, take(), rows), ...valid };
      case "float": return { values: typed(Float64Array, take(), rows), ...valid };
      case "f32": return { values: typed(Float32Array, take(), rows), ...valid };
      case "text": {
        const offsets = take();
        return { offsets: typed(Int32Array, offsets, offsets.length === 0 ? 0 : rows + 1), values: take(), ...valid };
      }
      case "vector": {
        take(); // Elements are never null.
        return { values: typed(Float32Array, take(), rows * kind.dim), ...valid };
      }
    }
  });
  return { rows, columns };
}

interface TypedArray<T> {
  readonly BYTES_PER_ELEMENT: number;
  new (buffer: ArrayBufferLike, offset: number, length: number): T;
}

function typed<T>(array: TypedArray<T>, bytes: Uint8Array, length: number): T {
  const aligned = bytes.byteOffset % array.BYTES_PER_ELEMENT === 0 ? bytes : bytes.slice();
  return new array(aligned.buffer, aligned.byteOffset, length);
}
