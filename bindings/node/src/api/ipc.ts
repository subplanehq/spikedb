import { ArteryError } from "./errors.js";
import { Builder, Reader, type Ref } from "./flat.js";

/** Arrow's units of time, by its numbers for them: seconds, milli-, micro- and nanoseconds. */
export type Unit = 0 | 1 | 2 | 3;

/** What a column holds. `size` is the length of every list, or 0 when they differ. */
export type Kind =
  | { type: "bool" | "text" | "bytes" | "null" }
  | { type: "int"; bits: number; signed: boolean }
  | { type: "float"; bits: number }
  | { type: "date"; bits: number }
  | { type: "time" | "duration"; unit: Unit }
  | { type: "timestamp"; unit: Unit; zone: string }
  | { type: "decimal"; bits: number; precision: number; scale: number }
  | { type: "fixed"; size: number }
  /** Of 32-bit floats, or of bytes that are compared bit by bit. */
  | { type: "vector"; dim: number; bytes: boolean }
  | { type: "struct"; fields: ColumnField[] }
  | { type: "list"; size: number; item: ColumnField; sorted?: boolean };

export interface ColumnField {
  name: string;
  kind: Kind;
  nullable: boolean;
  metadata: Map<string, string>;
}

/** An array that holds the numbers of a column. */
export type Numbers =
  | Int8Array | Uint8Array | Int16Array | Uint16Array | Int32Array | Uint32Array
  | BigInt64Array | BigUint64Array | Float32Array | Float64Array;

/** One column laid out as Arrow lays it out. */
export interface Column {
  /**
   * Bits for `bool`, UTF-8 for `text`, bytes for `bytes`, `fixed` and `decimal`, 16-bit patterns for the
   * smallest `float`, otherwise one element a value. Empty for what holds other columns.
   */
  values: Numbers;
  /** Where each text or list ends, after a leading 0. */
  offsets?: Int32Array;
  /** A bit a row, set where there is a value. Absent when there are no nulls. */
  valid?: Uint8Array;
  /** The fields of a struct, or the items of all lists together. */
  inside?: Column[];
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
const NULL = 1;
const BINARY = 4;
const DECIMAL = 7;
const DATE = 8;
const TIME = 9;
const TIMESTAMP = 10;
const LIST = 12;
const STRUCT = 13;
const FIXED_SIZE_BINARY = 15;
const FIXED_SIZE_LIST = 16;
const MAP = 17;
const DURATION = 18;

/** How a column's numbers are held, for the kinds that hold numbers. */
export function numbersOf(kind: Kind): { new (length: number): Numbers; new (buffer: ArrayBufferLike, offset: number, length: number): Numbers; readonly BYTES_PER_ELEMENT: number } | null {
  switch (kind.type) {
    case "int": {
      if (kind.bits === 64) return kind.signed ? BigInt64Array : BigUint64Array;
      if (kind.bits === 32) return kind.signed ? Int32Array : Uint32Array;
      if (kind.bits === 16) return kind.signed ? Int16Array : Uint16Array;
      return kind.signed ? Int8Array : Uint8Array;
    }
    case "float": return kind.bits === 64 ? Float64Array : kind.bits === 32 ? Float32Array : Uint16Array;
    case "date": return kind.bits === 64 ? BigInt64Array : Int32Array;
    case "time": return kind.unit < 2 ? Int32Array : BigInt64Array;
    case "timestamp":
    case "duration": return BigInt64Array;
    default: return null;
  }
}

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
  const add = (kind: Kind, column: Column, rows: number): void => {
    let nulls = 0;
    if (kind.type === "null") nulls = rows;
    else if (column.valid) for (let row = 0; row < rows; row++) if (!bit(column.valid, row)) nulls++;
    nodes.push([rows, nulls]);
    if (kind.type === "null") return;
    push(nulls > 0 ? column.valid : undefined);
    if (kind.type === "struct") return kind.fields.forEach((f, i) => add(f.kind, column.inside![i]!, rows));
    if (column.offsets) push(column.offsets);
    if (kind.type === "list") return add(kind.item.kind, column.inside![0]!, kind.size > 0 ? rows * kind.size : column.offsets!.at(-1)!);
    if (kind.type === "vector") {
      nodes.push([rows * kind.dim, 0]);
      push();
    }
    push(column.values);
  };
  batch.columns.forEach((column, i) => add(fields[i]!.kind, column, batch.rows));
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
  const refs = fields.map((f) => fieldRef(b, f));
  const all = b.refs(refs);
  return b.table([b.i16(0), b.ref(all)]);
}

const FLOAT_ITEM: Kind = { type: "float", bits: 32 };
const BYTE_ITEM: Kind = { type: "int", bits: 8, signed: false };

function childrenOf(kind: Kind): ColumnField[] {
  switch (kind.type) {
    case "vector": return [{ name: "item", kind: kind.bytes ? BYTE_ITEM : FLOAT_ITEM, nullable: true, metadata: new Map() }];
    case "list": return [kind.item];
    case "struct": return kind.fields;
    default: return [];
  }
}

function fieldRef(b: Builder, { name, kind, nullable, metadata }: ColumnField): Ref {
  const nameAt = b.string(name);
  const children = b.refs(childrenOf(kind).map((child) => fieldRef(b, child)));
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
    case "bytes": return [BINARY, b.table([])];
    case "null": return [NULL, b.table([])];
    case "int": return [INT, b.table([b.i32(kind.bits), b.i8(kind.signed ? 1 : 0)])];
    case "float": return [FLOAT, b.table([b.i16(kind.bits === 64 ? 2 : kind.bits === 32 ? 1 : 0)])];
    case "date": return [DATE, b.table([b.i16(kind.bits === 64 ? 1 : 0)])];
    case "time": return [TIME, b.table([b.i16(kind.unit), b.i32(kind.unit < 2 ? 32 : 64)])];
    case "timestamp": {
      const zone = kind.zone === "" ? undefined : b.ref(b.string(kind.zone));
      return [TIMESTAMP, b.table([b.i16(kind.unit), zone])];
    }
    case "duration": return [DURATION, b.table([b.i16(kind.unit)])];
    case "decimal": return [DECIMAL, b.table([b.i32(kind.precision), b.i32(kind.scale), b.i32(kind.bits)])];
    case "fixed": return [FIXED_SIZE_BINARY, b.table([b.i32(kind.size)])];
    case "struct": return [STRUCT, b.table([])];
    case "list": return kind.sorted !== undefined ? [MAP, b.table([b.i8(kind.sorted ? 1 : 0)])] : kind.size > 0 ? [FIXED_SIZE_LIST, b.table([b.i32(kind.size)])] : [LIST, b.table([])];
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
    if (view.getInt32(at, true) !== -1) throw new ArteryError("Corrupt", "Damaged result");
    if (length === 0) break;
    const head = Reader.root(view, at + 8);
    const body = at + 8 + length;
    const inner = head.table(2)!;
    if (head.i8(1) === SCHEMA) out.fields = inner.tables(1).map((f) => readField(f));
    else if (head.i8(1) === BATCH) out.batches.push(readBatch(out.fields, inner, bytes, body));
    at = body + pad8(head.i64(3));
  }
  return out;
}

function readField(f: Reader, inList = false): ColumnField {
  const metadata = new Map(f.tables(6).map((pair) => [pair.string(0), pair.string(1)]));
  return { name: f.string(0), kind: readKind(f, inList), nullable: f.i8(1) !== 0, metadata };
}

/** The engine writes every number of a type, also those that Arrow lets a writer leave out. */
function readKind(f: Reader, inList: boolean): Kind {
  const type = f.table(3)!;
  switch (f.i8(2)) {
    case BOOL: return { type: "bool" };
    case UTF8: return { type: "text" };
    case BINARY: return { type: "bytes" };
    case NULL: return { type: "null" };
    case INT: return { type: "int", bits: type.i32(0), signed: type.i8(1) !== 0 };
    case FLOAT: return { type: "float", bits: [16, 32, 64][type.i16(0)]! };
    case DATE: return { type: "date", bits: type.i16(0) === 0 ? 32 : 64 };
    case TIME: return { type: "time", unit: type.i16(0) as Unit };
    case TIMESTAMP: return { type: "timestamp", unit: type.i16(0) as Unit, zone: type.string(1) };
    case DURATION: return { type: "duration", unit: type.i16(0) as Unit };
    case DECIMAL: return { type: "decimal", precision: type.i32(0), scale: type.i32(1), bits: type.i32(2) };
    case FIXED_SIZE_BINARY: return { type: "fixed", size: type.i32(0) };
    case STRUCT: return { type: "struct", fields: f.tables(5).map((child) => readField(child, inList)) };
    case LIST: return { type: "list", size: 0, item: readField(f.tables(5)[0]!, true) };
    case MAP: return { type: "list", size: 0, sorted: type.i8(0) !== 0, item: readField(f.tables(5)[0]!, true) };
    case FIXED_SIZE_LIST: {
      const item = readField(f.tables(5)[0]!, true);
      const size = type.i32(0);
      if (!inList && item.kind.type === "float" && item.kind.bits === 32) return { type: "vector", dim: size, bytes: false };
      if (!inList && item.kind.type === "int" && item.kind.bits === 8 && !item.kind.signed) return { type: "vector", dim: size, bytes: true };
      return { type: "list", size, item };
    }
  }
  throw new ArteryError("Unsupported", `Unknown type '${f.string(0)}'`);
}

function readBatch(fields: ColumnField[], head: Reader, bytes: Uint8Array, body: number): Batch {
  const buffers = head.pairs(2);
  let next = 0;
  const take = (): Uint8Array => {
    const [offset, length] = buffers[next++]!;
    return bytes.subarray(body + offset, body + offset + length);
  };
  const read = (kind: Kind, rows: number): Column => {
    if (kind.type === "null") return { values: NOTHING };
    const bits = take();
    const valid = bits.length > 0 ? { valid: bits } : {};
    const array = numbersOf(kind);
    if (array) return { values: typed(array, take(), rows), ...valid };
    switch (kind.type) {
      case "text":
      case "bytes": {
        const offsets = readOffsets(take(), rows);
        return { offsets, values: take(), ...valid };
      }
      case "struct": return { values: NOTHING, inside: kind.fields.map((f) => read(f.kind, rows)), ...valid };
      case "list": {
        if (kind.size > 0) return { values: NOTHING, inside: [read(kind.item.kind, rows * kind.size)], ...valid };
        const offsets = readOffsets(take(), rows);
        return { values: NOTHING, offsets, inside: [read(kind.item.kind, offsets.at(-1) ?? 0)], ...valid };
      }
      case "vector": {
        take(); // Elements are never null.
        return { values: typed<Numbers>(kind.bytes ? Uint8Array : Float32Array, take(), rows * kind.dim), ...valid };
      }
      default: return { values: take(), ...valid };
    }
  };
  const rows = head.i64(0);
  return { rows, columns: fields.map(({ kind }) => read(kind, rows)) };
}

const NOTHING = new Uint8Array(0);

function readOffsets(bytes: Uint8Array, rows: number): Int32Array {
  return typed(Int32Array, bytes, bytes.length === 0 ? 0 : rows + 1);
}

interface TypedArray<T> {
  readonly BYTES_PER_ELEMENT: number;
  new (buffer: ArrayBufferLike, offset: number, length: number): T;
}

function typed<T>(array: TypedArray<T>, bytes: Uint8Array, length: number): T {
  const aligned = bytes.byteOffset % array.BYTES_PER_ELEMENT === 0 ? bytes : bytes.slice();
  return new array(aligned.buffer, aligned.byteOffset, length);
}
