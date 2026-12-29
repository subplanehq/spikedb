import type { Schema, Table as ArrowTable } from "apache-arrow";
import { ArteryError } from "./errors.js";
import { type Batch, bit, type Column, type ColumnField, encode, type Kind, numbersOf, type Rows, type Unit } from "./ipc.js";

/** Rows to store: plain objects, or an Arrow table from any version of `apache-arrow`. */
export type Data = Record<string, unknown>[] | ArrowTable;
export type SchemaLike = Schema;

/** A vector in a result: a `Float32Array`, also for a vector of bytes, that also answers to the methods of an Arrow vector. */
export class Vector extends Float32Array {
  static get [Symbol.species](): Float32ArrayConstructor {
    return Float32Array;
  }
  toArray(): Float32Array {
    return new Float32Array(this);
  }
  get(index: number): number | null {
    return this[index] ?? null;
  }
  toJSON(): number[] {
    return Array.from(this);
  }
}

/** A list in a result: an array that also answers to the methods of an Arrow vector. */
export class List extends Array<unknown> {
  static get [Symbol.species](): ArrayConstructor {
    return Array;
  }
  toArray(): unknown[] {
    return Array.from(this);
  }
  get(index: number): unknown {
    return this[index] ?? null;
  }
}

const NONE: ReadonlyMap<string, string> = new Map();

function isArrow(data: unknown): data is ArrowTable {
  return typeof data === "object" && data !== null && "schema" in data && "batches" in data;
}

/** Columns for a new table, whose types come from `schema` or, without one, from the values. */
export function newTable(data: Data, schema?: SchemaLike): Rows {
  if (isArrow(data)) return fromArrow(data, schema ? fieldsOf(schema) : fieldsOf(data.schema));
  checkRows(data);
  if (schema) return fromObjects(data, fieldsOf(schema));
  if (data.length === 0) throw new ArteryError("Invalid", "At least one record or a schema needs to be provided");
  return fromObjects(data, infer(data));
}

/** Columns for rows joining a table that has `fields`. */
export function moreRows(data: Data, fields: ColumnField[]): Rows {
  return isArrow(data) ? fromArrow(data, fields) : fromObjects(data, fields);
}

/** As `moreRows`, with only the columns that `data` has. No objects have every column. */
export function someRows(data: Data, fields: ColumnField[]): Rows {
  if (!isArrow(data)) checkRows(data);
  if (!isArrow(data) && data.length === 0) return moreRows(data, fields);
  const names = isArrow(data) ? data.schema.fields.map((f) => String(f.name)) : data.flatMap((row) => Object.keys(row));
  const given = new Set(names);
  return moreRows(data, fields.filter((f) => given.has(f.name)));
}

export function noRows(schema: SchemaLike): Rows {
  return { fields: fieldsOf(schema), batches: [] };
}

const DICTIONARY = -1;
const NULL = 1;
const INT = 2;
const FLOAT = 3;
const BINARY = 4;
const TEXT = 5;
const BOOL = 6;
const DECIMAL = 7;
const DATE = 8;
const TIME = 9;
const TIMESTAMP = 10;
const LIST = 12;
const STRUCT = 13;
const FIXED_BINARY = 15;
const FIXED_LIST = 16;
const MAP = 17;
const DURATION = 18;
const LONG_BINARY = 19;
const LONG_TEXT = 20;

interface ArrowType {
  typeId: number;
  precision?: number;
  scale?: number;
  bitWidth?: number;
  byteWidth?: number;
  isSigned?: boolean;
  unit?: number;
  timezone?: string | null;
  listSize?: number;
  keysSorted?: boolean;
  children?: ArrowField[] | null;
  dictionary?: ArrowType;
}

interface ArrowField {
  name: string;
  type: ArrowType;
  nullable: boolean;
  metadata?: ReadonlyMap<string, string>;
}

function fieldsOf(schema: SchemaLike): ColumnField[] {
  return (schema.fields as unknown as ArrowField[]).map((f) => fieldOf(f, f.name, false));
}

function fieldOf(f: ArrowField, path: string, inList: boolean): ColumnField {
  const metadata = new Map<string, string>(f.metadata ?? NONE);
  return { name: f.name, kind: kindOf(path, f.type, metadata, inList), nullable: f.nullable, metadata };
}

function kindOf(name: string, type: ArrowType, metadata: Map<string, string>, inList: boolean): Kind {
  switch (type.typeId) {
    case DICTIONARY: return kindOf(name, type.dictionary!, metadata, inList);
    case NULL: return { type: "null" };
    case BOOL: return { type: "bool" };
    case TEXT:
    case LONG_TEXT: return { type: "text" };
    case BINARY:
    case LONG_BINARY: return { type: "bytes" };
    case FLOAT: return { type: "float", bits: [16, 32, 64][type.precision!]! };
    case INT: return { type: "int", bits: type.bitWidth!, signed: type.isSigned! };
    case DATE: return { type: "date", bits: type.unit === 0 ? 32 : 64 };
    case TIME: return { type: "time", unit: type.unit as Unit };
    case TIMESTAMP: return { type: "timestamp", unit: type.unit as Unit, zone: type.timezone ?? "" };
    case DURATION: return { type: "duration", unit: type.unit as Unit };
    case DECIMAL: return { type: "decimal", bits: type.bitWidth ?? 128, precision: type.precision!, scale: type.scale! };
    case FIXED_BINARY: return { type: "fixed", size: type.byteWidth! };
    case STRUCT: return { type: "struct", fields: type.children!.map((f) => fieldOf(f, `${name}.${f.name}`, inList)) };
    case LIST: return { type: "list", size: 0, item: fieldOf(type.children![0]!, name, true) };
    case MAP: return { type: "list", size: 0, sorted: !!type.keysSorted, item: fieldOf(type.children![0]!, name, true) };
    case FIXED_LIST: {
      const item = type.children![0]!;
      const ofBytes = item.type.typeId === INT && item.type.bitWidth === 8 && item.type.isSigned === false;
      if (!inList && ofBytes) return { type: "vector", dim: type.listSize!, bytes: true };
      if (inList || item.type.typeId !== FLOAT) return { type: "list", size: type.listSize!, item: fieldOf(item, name, true) };
      if (item.type.precision === 0 && !metadata.has("artery.encoding")) metadata.set("artery.encoding", "f16");
      return { type: "vector", dim: type.listSize!, bytes: false };
    }
  }
  throw new ArteryError("Unsupported", `Unsupported type ${String(type)} in '${name}'`);
}

function infer(rows: Record<string, unknown>[]): ColumnField[] {
  const names = new Set(rows.flatMap((row) => Object.keys(row)));
  return [...names].map((name) => inferField(name, name, rows.map((row) => row[name]), false));
}

function inferField(name: string, path: string, values: unknown[], inList: boolean): ColumnField {
  const at = values.findIndex((value) => value !== null && value !== undefined);
  const kind = at < 0 ? null : inferKind(path, values, at, inList);
  if (!kind) throw new ArteryError("Invalid", `Cannot infer data type for field ${path}`);
  return { name, kind, nullable: true, metadata: new Map() };
}

function inferKind(path: string, values: unknown[], at: number, inList: boolean): Kind | null {
  const value = values[at];
  switch (typeof value) {
    case "number": return { type: "float", bits: 64 };
    case "bigint": return { type: "int", bits: 64, signed: true };
    case "boolean": return { type: "bool" };
    case "string": return { type: "text" };
  }
  if (value instanceof Date) return { type: "timestamp", unit: 1, zone: "" };
  if (value instanceof Uint8Array) {
    const vector = !inList && value.length > 0 && /vector|embedding/i.test(path);
    return vector ? { type: "vector", dim: value.length, bytes: true } : { type: "bytes" };
  }
  const list = items(value);
  if (list) {
    const vector = !inList && list.length > 0 && numbers(value);
    if (vector && (/vector|embedding/i.test(path) || !Array.isArray(value))) return { type: "vector", dim: list.length, bytes: false };
    const all = values.flatMap((one) => Array.from(items(one) ?? []));
    if (all.every((one) => one === null || one === undefined)) return null;
    return { type: "list", size: 0, item: inferField("item", path, all, true) };
  }
  if (isRecord(value)) {
    const records = values.filter(isRecord);
    const names = new Set(records.flatMap((one) => Object.keys(one)));
    return { type: "struct", fields: [...names].map((name) => inferField(name, `${path}.${name}`, records.map((one) => one[name]), inList)) };
  }
  throw new ArteryError("Unsupported", `Cannot infer data type for field ${path} at row ${at}`);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || ArrayBuffer.isView(value)) return false;
  return !(value instanceof Date || value instanceof Map || value instanceof Set || items(value));
}

function items(value: unknown): ArrayLike<unknown> | null {
  if (Array.isArray(value)) return value;
  if (ArrayBuffer.isView(value) && !(value instanceof DataView)) return value as unknown as ArrayLike<unknown>;
  const vector = value as { get?: unknown; toArray?: unknown } | null | undefined;
  if (typeof vector?.get === "function" && typeof vector.toArray === "function") return Array.from(value as Iterable<unknown>);
  return null;
}

function numbers(value: unknown): ArrayLike<number> | null {
  if (value instanceof Float32Array || value instanceof Float64Array || value instanceof Uint8Array) return value;
  if (Array.isArray(value)) return typeof value[0] === "number" ? value : null;
  if (typeof value === "object" && value !== null && "toArray" in value) {
    return numbers((value as { toArray(): unknown }).toArray());
  }
  return null;
}

/** A query vector as the engine takes it. Always a copy, so the caller may reuse theirs. */
export function queryVector(value: unknown): Float32Array {
  const list = numbers(value);
  if (!list || list.length === 0) throw new ArteryError("Invalid", "Empty vector");
  const out = new Float32Array(list.length);
  for (let i = 0; i < list.length; i++) out[i] = element(list[i], "vector");
  return out;
}

function element(value: unknown, what: string): number {
  if (typeof value !== "number") throw new ArteryError("Invalid", `${what}: ${String(value)}`);
  return value;
}

function checkRows(rows: unknown): void {
  if (!Array.isArray(rows)) throw new ArteryError("Invalid", "Expected rows");
  const at = rows.findIndex((row) => typeof row !== "object" || row === null || Array.isArray(row));
  if (at >= 0) throw new ArteryError("Invalid", `Bad row ${at}`);
}

function fromObjects(rows: Record<string, unknown>[], fields: ColumnField[]): Rows {
  checkRows(rows);
  const known = new Set(fields.map((f) => f.name));
  rows.forEach((row, at) => {
    for (const name of Object.keys(row)) {
      if (!known.has(name)) throw new ArteryError("Invalid", `Found field not in schema: ${name} at row ${at}`);
    }
  });
  const columns = fields.map((f) => fill(f, rows.length, (at) => rows[at]![f.name]));
  return { fields, batches: rows.length === 0 ? [] : [{ rows: rows.length, columns }] };
}

function fromArrow(table: ArrowTable, fields: ColumnField[]): Rows {
  const names = table.schema.fields.map((f) => String(f.name));
  const extra = names.find((name) => !fields.some((f) => f.name === name));
  if (extra !== undefined) throw new ArteryError("Invalid", `Found field not in schema: ${extra}`);
  const twice = names.find((name, i) => names.indexOf(name) !== i);
  if (twice !== undefined) throw new ArteryError("Invalid", `Duplicate field ${twice}`);
  const columns = fields.map((f) => {
    const i = names.indexOf(f.name);
    const source = i < 0 ? null : table.getChildAt(i);
    return fill(f, table.numRows, (at) => source?.get(at));
  });
  return { fields, batches: table.numRows === 0 ? [] : [{ rows: table.numRows, columns }] };
}

function fill({ name, kind, nullable }: ColumnField, rows: number, get: (row: number) => unknown, path = name): Column {
  const valid = new Uint8Array((rows + 7) >> 3);
  let nulls = 0;
  const each = (put: (value: unknown, row: number) => boolean): void => {
    for (let row = 0; row < rows; row++) {
      const value = get(row);
      if (value === null || value === undefined) {
        if (nullable === false) throw new ArteryError("Invalid", `Column '${path}' is not nullable`);
        nulls++;
        continue;
      }
      if (!put(value, row)) {
        const found = Array.isArray(value) ? "a list" : typeof value === "string" ? "a string" : String(value);
        throw new ArteryError("Invalid", `Column '${path}' holds ${describe(kind)}, but row ${row} has ${found}`);
      }
      valid[row >> 3]! |= 1 << (row & 7);
    }
  };
  const done = (column: Column): Column => (nulls > 0 ? { ...column, valid } : column);

  const array = numbersOf(kind);
  if (array) {
    const values = new array(rows);
    each((value, row) => {
      const number = toNumber(kind, value);
      if (number === null) return false;
      values[row] = number;
      return kind.type === "float" || values[row] === number;
    });
    return done({ values });
  }
  switch (kind.type) {
    case "null": {
      each(() => false);
      return { values: new Uint8Array(0) };
    }
    case "bool": {
      const values = new Uint8Array((rows + 7) >> 3);
      each((value, row) => {
        if (value === true) values[row >> 3]! |= 1 << (row & 7);
        return typeof value === "boolean";
      });
      return done({ values });
    }
    case "text":
    case "bytes": {
      const encoder = new TextEncoder();
      const offsets = new Int32Array(rows + 1);
      let values = new Uint8Array(rows * 16);
      const ends = new Int32Array(rows).fill(-1);
      let used = 0;
      each((value, row) => {
        const bytes = kind.type === "bytes" ? toBytes(value) : null;
        if (!bytes && (kind.type === "bytes" || typeof value !== "string")) return false;
        const most = bytes ? bytes.length : (value as string).length * 3;
        if (used + most > values.length) {
          const grown = new Uint8Array(Math.max(values.length * 2, used + most));
          grown.set(values.subarray(0, used));
          values = grown;
        }
        if (bytes) values.set(bytes, used);
        used += bytes ? bytes.length : encoder.encodeInto(value as string, values.subarray(used)).written;
        if (used > 0x7fffffff) throw new ArteryError("Invalid", `${path}: over 2 GB`);
        ends[row] = used;
        return true;
      });
      setOffsets(offsets, ends);
      return done({ values: values.subarray(0, used), offsets });
    }
    case "fixed":
    case "decimal": {
      const size = kind.type === "fixed" ? kind.size : kind.bits / 8;
      const values = new Uint8Array(rows * size);
      each((value, row) => {
        const bytes = kind.type === "decimal" ? toDecimal(kind, value) : toBytes(value);
        if (bytes?.length !== size) return false;
        values.set(bytes, row * size);
        return true;
      });
      return done({ values });
    }
    case "vector": {
      const values = new (kind.bytes ? Uint8Array : Float32Array)(rows * kind.dim);
      each((value, row) => {
        const list = numbers(value);
        if (!list) return false;
        if (list.length !== kind.dim) {
          throw new ArteryError("Dimension", `${path}[${row}]: expected ${kind.dim}, got ${list.length}`);
        }
        if (Array.isArray(list)) for (const n of list) element(n, path);
        if (kind.bytes && Array.prototype.some.call(list, (n: number) => !(n >= 0 && n <= 255 && Number.isInteger(n)))) {
          throw new ArteryError("Invalid", `${path}[${row}]: must be 0 to 255`);
        }
        values.set(list, row * kind.dim);
        return true;
      });
      return done({ values });
    }
    case "struct": {
      const known = new Set(kind.fields.map((f) => f.name));
      each((value, row) => {
        if (!isRecord(value)) return false;
        const extra = Object.keys(value).find((key) => !known.has(key));
        if (extra !== undefined) throw new ArteryError("Invalid", `Found field not in schema: ${path}.${extra} at row ${row}`);
        return true;
      });
      const inside = kind.fields.map((f) => fill(f, rows, (row) => (get(row) as Record<string, unknown> | null | undefined)?.[f.name], `${path}.${f.name}`));
      return done({ values: new Uint8Array(0), inside });
    }
    case "list": {
      const all: unknown[] = [];
      const ends = new Int32Array(rows).fill(-1);
      const pair = kind.sorted !== undefined && kind.item.kind.type === "struct" ? kind.item.kind.fields.map((f) => f.name) : null;
      each((value, row) => {
        const list = items(value) ?? (pair && value && typeof value === "object" && typeof (value as Iterable<unknown>)[Symbol.iterator] === "function" ? Array.from(value as Iterable<unknown>) : null);
        if (!list || (kind.size > 0 && list.length !== kind.size)) return false;
        if (kind.size > 0) all.length = row * kind.size;
        for (let i = 0; i < list.length; i++) {
          const entry = list[i];
          all.push(pair && Array.isArray(entry) ? { [pair[0]!]: entry[0], [pair[1]!]: entry[1] } : entry);
        }
        ends[row] = all.length;
        return true;
      });
      if (kind.size > 0) all.length = rows * kind.size;
      const inside = [fill(kind.item, all.length, (i) => all[i], path)];
      if (kind.size > 0) return done({ values: new Uint8Array(0), inside });
      const offsets = new Int32Array(rows + 1);
      setOffsets(offsets, ends);
      return done({ values: new Uint8Array(0), offsets, inside });
    }
  }
  throw new ArteryError("Unsupported", `Column '${path}'`);
}

function setOffsets(offsets: Int32Array, ends: Int32Array): void {
  for (let row = 0; row < ends.length; row++) offsets[row + 1] = ends[row] === -1 ? offsets[row]! : ends[row]!;
}

function toBytes(value: unknown): Uint8Array | null {
  if (value instanceof ArrayBuffer) return new Uint8Array(value);
  return ArrayBuffer.isView(value) ? new Uint8Array(value.buffer, value.byteOffset, value.byteLength) : null;
}

const PER_SECOND = [1, 1e3, 1e6, 1e9] as const;
const DAY = 86_400_000;

function toNumber(kind: Kind, value: unknown): number | bigint | null {
  if (kind.type === "float") {
    if (typeof value !== "number") return null;
    return kind.bits === 16 ? toHalf(value) : value;
  }
  const array = numbersOf(kind);
  const wide = array === BigInt64Array || array === BigUint64Array;
  let number = value instanceof Date ? value.getTime() : value;
  if (typeof number === "number" && kind.type === "date" && kind.bits === 32) number = Math.floor(number / DAY);
  if (typeof number === "number" && kind.type === "timestamp") {
    if (!Number.isFinite(number)) return null;
    const whole = Math.floor(number);
    if (kind.unit === 0) return BigInt(Math.floor(number / 1000));
    const scale = PER_SECOND[kind.unit] / 1000;
    return BigInt(whole) * BigInt(scale) + BigInt(Math.round((number - whole) * scale));
  }
  if (value instanceof Date && kind.type !== "date") return null;
  if (typeof number === "bigint") return wide ? number : Number(number);
  if (typeof number !== "number" || !Number.isSafeInteger(number)) return null;
  return wide ? BigInt(number) : number;
}

function toHalf(value: number): number {
  const sign = value < 0 || Object.is(value, -0) ? 0x8000 : 0;
  const size = Math.abs(value);
  if (Number.isNaN(value)) return 0x7e00;
  if (size >= 65520) return sign | 0x7c00;
  const exponent = Math.max(Math.floor(Math.log2(size || 1e-9)), -14);
  const steps = size / 2 ** (exponent - 10);
  const low = Math.floor(steps);
  const up = steps - low > 0.5 || (steps - low === 0.5 && low % 2 === 1);
  return sign | (((exponent + 14) << 10) + low + (up ? 1 : 0));
}

function fromHalf(bits: number): number {
  const sign = bits & 0x8000 ? -1 : 1;
  const [exponent, steps] = [(bits >> 10) & 31, bits & 1023];
  if (exponent === 31) return steps === 0 ? sign * Infinity : NaN;
  return sign * (exponent === 0 ? steps * 2 ** -24 : (1024 + steps) * 2 ** (exponent - 25));
}

function toDecimal(kind: Kind & { type: "decimal" }, value: unknown): Uint8Array | null {
  if (ArrayBuffer.isView(value)) return toBytes(value);
  if (typeof value !== "string" && typeof value !== "number" && typeof value !== "bigint") return null;
  const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(String(value));
  if (!match || !(match[2] || match[3])) return null;
  const fraction = (match[3] ?? "").replace(/0+$/, "");
  if (fraction.length > kind.scale) return null;
  const digits = BigInt(match[2] + fraction.padEnd(kind.scale, "0"));
  if (digits >= 10n ** BigInt(kind.precision)) return null;
  let left = BigInt.asUintN(kind.bits, match[1] === "-" ? -digits : digits);
  return Uint8Array.from({ length: kind.bits / 8 }, () => {
    const byte = Number(left & 255n);
    left >>= 8n;
    return byte;
  });
}

function fromDecimal({ bits, scale }: Kind & { type: "decimal" }, bytes: Uint8Array): string {
  let value = 0n;
  for (let i = bytes.length - 1; i >= 0; i--) value = (value << 8n) | BigInt(bytes[i]!);
  value = BigInt.asIntN(bits, value);
  if (scale <= 0) return String(value * 10n ** BigInt(-scale));
  const digits = String(value < 0n ? -value : value).padStart(scale + 1, "0");
  return `${value < 0n ? "-" : ""}${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
}

const DESCRIBE: Record<string, string> = { float: "numbers", text: "strings", list: "lists" };
const describe = (k: Kind): string => DESCRIBE[k.type] ?? k.type;

/** One column to return: where it is in the result, and what to call it. */
export interface Pick {
  from: number;
  name: string;
}

/** Plain objects, one a row. */
export function toObjects(rows: Rows, picks: Pick[], skip = 0, take = Infinity): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = [];
  for (const batch of rows.batches) {
    const getters = picks.map(({ from }) => getter(rows.fields[from]!.kind, batch.columns[from]!));
    for (let row = 0; row < batch.rows && out.length < take; row++) {
      if (skip > 0) {
        skip--;
        continue;
      }
      const object: Record<string, unknown> = {};
      for (let i = 0; i < picks.length; i++) put(object, picks[i]!.name, getters[i]!(row));
      out.push(object);
    }
  }
  return out;
}

function put(object: Record<string, unknown>, name: string, value: unknown): void {
  if (name !== "__proto__") object[name] = value;
  else Object.defineProperty(object, name, { value, enumerable: true, configurable: true, writable: true });
}

function getter(kind: Kind, column: Column): (row: number) => unknown {
  const { valid } = column;
  const read = reader(kind, column);
  return valid ? (row) => (bit(valid, row) ? read(row) : null) : read;
}

function reader(kind: Kind, { values, offsets, inside }: Column): (row: number) => unknown {
  const piece = (from: number, to: number): Uint8Array => (values as Uint8Array).slice(from, to);
  switch (kind.type) {
    case "null": return () => null;
    case "bool": return (row) => bit(values as Uint8Array, row);
    case "text": {
      const decoder = new TextDecoder("utf-8", { ignoreBOM: true });
      return (row) => decoder.decode((values as Uint8Array).subarray(offsets![row], offsets![row + 1]));
    }
    case "bytes": return (row) => piece(offsets![row]!, offsets![row + 1]!);
    case "fixed": return (row) => piece(row * kind.size, (row + 1) * kind.size);
    case "decimal": return (row) => fromDecimal(kind, piece((row * kind.bits) / 8, ((row + 1) * kind.bits) / 8));
    case "vector": return (row) => new Vector((values as Float32Array | Uint8Array).subarray(row * kind.dim, (row + 1) * kind.dim));
    case "date": return kind.bits === 32 ? (row) => (values[row] as number) * DAY : (row) => Number(values[row]);
    case "timestamp": {
      if (kind.unit === 0) return (row) => Number(values[row]) * 1000;
      const scale = BigInt(PER_SECOND[kind.unit] / 1000);
      return (row) => {
        const value = values[row] as bigint;
        return Number(value / scale) + Number(value % scale) / Number(scale);
      };
    }
    case "float": return kind.bits === 16 ? (row) => fromHalf(values[row] as number) : (row) => values[row];
    case "struct": {
      const getters = kind.fields.map((f, i) => getter(f.kind, inside![i]!));
      return (row) => {
        const object: Record<string, unknown> = {};
        kind.fields.forEach((f, i) => put(object, f.name, getters[i]!(row)));
        return object;
      };
    }
    case "list": {
      const item = getter(kind.item.kind, inside![0]!);
      return (row) => {
        const [from, to] = kind.size > 0 ? [row * kind.size, (row + 1) * kind.size] : [offsets![row]!, offsets![row + 1]!];
        const list = new List();
        for (let i = from; i < to; i++) list.push(item(i));
        return list;
      };
    }
    default: return (row) => values[row];
  }
}

/** The same rows as an Arrow table. Needs the optional `apache-arrow` package. */
export async function toArrow(rows: Rows, picks: Pick[], skip = 0, take?: number): Promise<ArrowTable> {
  const fields = picks.map(({ from, name }) => ({ ...rows.fields[from]!, name }));
  const batches = rows.batches.map((batch): Batch => ({ rows: batch.rows, columns: picks.map(({ from }) => batch.columns[from]!) }));
  const table = (await arrow()).tableFromIPC(encode({ fields, batches }));
  return skip > 0 || take !== undefined ? table.slice(skip, take === undefined ? undefined : skip + take) : table;
}

async function arrow(): Promise<typeof import("apache-arrow")> {
  try {
    return await import("apache-arrow");
  } catch (cause) {
    throw Object.assign(new ArteryError("Unsupported", "Needs apache-arrow"), { cause });
  }
}
