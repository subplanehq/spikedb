import type { Schema, Table as ArrowTable } from "apache-arrow";
import { ArteryError } from "./errors.js";
import { type Batch, bit, type Column, type ColumnField, encode, type Kind, type Rows } from "./ipc.js";

/** Rows to store: plain objects, or an Arrow table from any version of `apache-arrow`. */
export type Data = Record<string, unknown>[] | ArrowTable;
export type SchemaLike = Schema;

/** A vector in a result: a `Float32Array` that also answers to the methods of an Arrow vector. */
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

// Arrow's type ids, spelled out so that a table made by another copy of apache-arrow works too.
const ARROW = { dictionary: -1, int: 2, float: 3, text: 5, bool: 6, list: 16, longText: 20 };

interface ArrowType {
  typeId: number;
  precision?: number;
  bitWidth?: number;
  isSigned?: boolean;
  listSize?: number;
  children?: { type: ArrowType }[] | null;
  dictionary?: ArrowType;
}

function fieldsOf(schema: SchemaLike): ColumnField[] {
  return schema.fields.map((f) => {
    const metadata = new Map<string, string>(f.metadata ?? NONE);
    const kind = kindOf(f.name, f.type as unknown as ArrowType, metadata);
    return { name: f.name, kind, nullable: f.nullable, metadata };
  });
}

function kindOf(name: string, type: ArrowType, metadata: Map<string, string>): Kind {
  switch (type.typeId) {
    case ARROW.dictionary: return kindOf(name, type.dictionary!, metadata);
    case ARROW.bool: return { type: "bool" };
    case ARROW.text:
    case ARROW.longText: return { type: "text" };
    case ARROW.float: return { type: "float" };
    case ARROW.int:
      if (type.isSigned === false && type.bitWidth === 64) break;
      return { type: "int" };
    case ARROW.list: {
      const item = type.children![0]!.type;
      if (item.typeId !== ARROW.float) break;
      if (item.precision === 0 && !metadata.has("artery.encoding")) metadata.set("artery.encoding", "f16");
      return { type: "vector", dim: type.listSize! };
    }
  }
  throw new ArteryError("Unsupported", `Column '${name}' has type ${String(type)}, which ArteryDB cannot store`);
}

/** LanceDB's rules: numbers are doubles, and a list of numbers is a vector if its name says so. */
function infer(rows: Record<string, unknown>[]): ColumnField[] {
  const found = new Map<string, Kind | null>();
  for (const [at, row] of rows.entries()) {
    for (const name of Object.keys(row)) {
      const value = row[name];
      const known = found.get(name);
      if (value === null || value === undefined) {
        if (known === undefined) found.set(name, null);
        continue;
      }
      if (known) {
        // Checked again, with a better message, when the column is filled.
        continue;
      }
      found.set(name, inferOne(name, value, at));
    }
  }
  return [...found].map(([name, kind]) => {
    if (!kind) {
      const why = `Failed to infer data type for field ${name}: every value is null`;
      throw new ArteryError("Invalid", `${why}. Consider providing an explicit schema.`);
    }
    return { name, kind, nullable: true, metadata: new Map() };
  });
}

function inferOne(name: string, value: unknown, row: number): Kind {
  switch (typeof value) {
    case "number": return { type: "float" };
    case "bigint": return { type: "int" };
    case "boolean": return { type: "bool" };
    case "string": return { type: "text" };
  }
  const list = numbers(value);
  const named = /vector|embedding/i.test(name);
  if (list && list.length > 0 && (named || !Array.isArray(value))) return { type: "vector", dim: list.length };
  const what = `Failed to infer data type for field ${name} at row ${row}`;
  const hint = list ? "Name a vector column '*vector*' or '*embedding*', or pass a Float32Array" : "It is not a value ArteryDB can store";
  throw new ArteryError("Unsupported", `${what}. ${hint}.`);
}

/** `value` as a list of numbers, if it is one. Arrow vectors have `toArray`. */
function numbers(value: unknown): ArrayLike<number> | null {
  if (value instanceof Float32Array || value instanceof Float64Array) return value;
  if (Array.isArray(value)) return typeof value[0] === "number" ? value : null;
  if (typeof value === "object" && value !== null && "toArray" in value) {
    return numbers((value as { toArray(): unknown }).toArray());
  }
  return null;
}

/** A query vector as the engine takes it. Always a copy, so the caller may reuse theirs. */
export function queryVector(value: unknown): Float32Array {
  const list = numbers(value);
  if (!list || list.length === 0) throw new ArteryError("Invalid", "The query vector must be a non-empty list of numbers");
  const out = new Float32Array(list.length);
  for (let i = 0; i < list.length; i++) out[i] = element(list[i], "The query vector");
  return out;
}

function element(value: unknown, what: string): number {
  if (typeof value !== "number") throw new ArteryError("Invalid", `${what} holds ${String(value)}, which is not a number`);
  return value;
}

/** Refuses what TypeScript would: otherwise `[5]` is a row in which every column is missing. */
function checkRows(rows: unknown): void {
  if (!Array.isArray(rows)) throw new ArteryError("Invalid", "Rows must be an array of objects or an Arrow table");
  const at = rows.findIndex((row) => typeof row !== "object" || row === null || Array.isArray(row));
  if (at >= 0) throw new ArteryError("Invalid", `Row ${at} is not an object`);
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
  if (twice !== undefined) throw new ArteryError("Invalid", `Field ${twice} is there twice`);
  const columns = fields.map((f) => {
    const source = names.includes(f.name) ? table.getChildAt(names.indexOf(f.name)) : null;
    return fill(f, table.numRows, (at) => source?.get(at));
  });
  return { fields, batches: table.numRows === 0 ? [] : [{ rows: table.numRows, columns }] };
}

/** One column of `rows` values. A missing value is a null. */
function fill({ name, kind }: ColumnField, rows: number, get: (row: number) => unknown): Column {
  const valid = new Uint8Array((rows + 7) >> 3);
  let nulls = 0;
  const each = (put: (value: unknown, row: number) => boolean): void => {
    for (let row = 0; row < rows; row++) {
      const value = get(row);
      if (value === null || value === undefined) {
        nulls++;
        continue;
      }
      if (!put(value, row)) {
        const found = Array.isArray(value) ? "a list" : typeof value === "string" ? "a string" : String(value);
        throw new ArteryError("Invalid", `Column '${name}' holds ${describe(kind)}, but row ${row} has ${found}`);
      }
      valid[row >> 3]! |= 1 << (row & 7);
    }
  };
  const done = (column: Column): Column => (nulls > 0 ? { ...column, valid } : column);

  switch (kind.type) {
    case "bool": {
      const values = new Uint8Array((rows + 7) >> 3);
      each((value, row) => {
        if (value === true) values[row >> 3]! |= 1 << (row & 7);
        return typeof value === "boolean";
      });
      return done({ values });
    }
    case "int": {
      const values = new BigInt64Array(rows);
      each((value, row) => {
        if (typeof value === "number" && Number.isSafeInteger(value)) values[row] = BigInt(value);
        else if (typeof value === "bigint" && BigInt.asIntN(64, value) === value) values[row] = value;
        else return false;
        return true;
      });
      return done({ values });
    }
    case "float": {
      const values = new Float64Array(rows);
      each((value, row) => {
        if (typeof value !== "number") return false;
        values[row] = value;
        return true;
      });
      return done({ values });
    }
    case "text": {
      const encoder = new TextEncoder();
      const offsets = new Int32Array(rows + 1);
      let values = new Uint8Array(rows * 16);
      const ends = new Int32Array(rows).fill(-1);
      let used = 0;
      each((value, row) => {
        if (typeof value !== "string") return false;
        // UTF-8 is at most three bytes for each UTF-16 unit.
        if (used + value.length * 3 > values.length) {
          const grown = new Uint8Array(Math.max(values.length * 2, used + value.length * 3));
          grown.set(values.subarray(0, used));
          values = grown;
        }
        used += encoder.encodeInto(value, values.subarray(used)).written;
        if (used > 0x7fffffff) throw new ArteryError("Invalid", `Column '${name}' has over 2 GB of text; add it in parts`);
        ends[row] = used;
        return true;
      });
      for (let row = 0; row < rows; row++) offsets[row + 1] = ends[row] === -1 ? offsets[row]! : ends[row]!;
      return done({ values: values.subarray(0, used), offsets });
    }
    case "vector": {
      const values = new Float32Array(rows * kind.dim);
      each((value, row) => {
        const list = numbers(value);
        if (!list) return false;
        if (list.length !== kind.dim) {
          const why = `Column '${name}' holds vectors of ${kind.dim}, but row ${row} has ${list.length}`;
          throw new ArteryError("Dimension", why);
        }
        if (Array.isArray(list)) for (const n of list) element(n, `Column '${name}', row ${row},`);
        values.set(list, row * kind.dim);
        return true;
      });
      return done({ values });
    }
  }
  throw new ArteryError("Unsupported", `Column '${name}' cannot be written`);
}

function describe(kind: Kind): string {
  switch (kind.type) {
    case "bool": return "true or false";
    case "int": return "64-bit integers";
    case "float": return "numbers";
    case "text": return "strings";
    default: return "vectors";
  }
}

/** One column to return: where it is in the result, and what to call it. */
export interface Pick {
  from: number;
  name: string;
}

/** Plain objects, one a row. */
export function toObjects(rows: Rows, picks: Pick[], skip = 0): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = [];
  for (const batch of rows.batches) {
    const getters = picks.map(({ from }) => getter(rows.fields[from]!.kind, batch.columns[from]!));
    for (let row = 0; row < batch.rows; row++) {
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

/** Assigning to `__proto__` would change the object's prototype instead of storing the value. */
function put(object: Record<string, unknown>, name: string, value: unknown): void {
  if (name !== "__proto__") object[name] = value;
  else Object.defineProperty(object, name, { value, enumerable: true, configurable: true, writable: true });
}

function getter(kind: Kind, { values, offsets, valid }: Column): (row: number) => unknown {
  const read = reader(kind, values, offsets);
  return valid ? (row) => (bit(valid, row) ? read(row) : null) : read;
}

function reader(kind: Kind, values: Column["values"], offsets?: Int32Array): (row: number) => unknown {
  switch (kind.type) {
    case "bool": return (row) => bit(values as Uint8Array, row);
    case "text": {
      const decoder = new TextDecoder("utf-8", { ignoreBOM: true });
      return (row) => decoder.decode((values as Uint8Array).subarray(offsets![row], offsets![row + 1]));
    }
    // A copy, so that keeping one row does not keep the whole result.
    case "vector": return (row) => new Vector((values as Float32Array).slice(row * kind.dim, (row + 1) * kind.dim));
    default: return (row) => values[row];
  }
}

/** The same rows as an Arrow table. Needs the optional `apache-arrow` package. */
export async function toArrow(rows: Rows, picks: Pick[], skip = 0): Promise<ArrowTable> {
  const fields = picks.map(({ from, name }) => ({ ...rows.fields[from]!, name }));
  const batches = rows.batches.map((batch): Batch => ({ rows: batch.rows, columns: picks.map(({ from }) => batch.columns[from]!) }));
  const table = (await arrow()).tableFromIPC(encode({ fields, batches }));
  return skip > 0 ? table.slice(skip) : table;
}

async function arrow(): Promise<typeof import("apache-arrow")> {
  try {
    return await import("apache-arrow");
  } catch (cause) {
    const why = "This call returns an Arrow object, so it needs the apache-arrow package: npm install apache-arrow";
    throw Object.assign(new ArteryError("Unsupported", why), { cause });
  }
}
