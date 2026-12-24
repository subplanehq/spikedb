// Sorts the constants of the linked module by the file that needs them, so that each file of the package can
// bring its own. The linker's `--emit-relocs` says which function uses which constant, and where every
// address is written, so that constants can still be moved.
import { number, sections } from "./order.mjs";
import { assign, FILES } from "./split.mjs";

const FUNCTION = 0, TABLE = 1, TABLE_I32 = 2, ADDRESS = 3, ADDRESS_SIGNED = 4, ADDRESS_I32 = 5;
const WITH_ADDEND = new Set([ADDRESS, ADDRESS_SIGNED, ADDRESS_I32]);

class Reader {
  constructor(bytes, at) {
    this.bytes = bytes;
    this.at = at;
  }
  byte = () => this.bytes[this.at++];
  number() {
    const [value, at] = number(this.bytes, this.at);
    this.at = at;
    return value;
  }
  signed() {
    let [value, shift, byte] = [0, 0, 0];
    do {
      byte = this.byte();
      value += (byte & 127) * 2 ** shift;
      shift += 7;
    } while (byte > 127);
    return byte & 64 ? value - 2 ** shift : value;
  }
  name() {
    const length = this.number();
    this.at += length;
    return this.bytes.toString("utf8", this.at - length, this.at);
  }
}

/** Writes `value` over the number of five bytes at `at`. */
function overwrite(bytes, at, value) {
  for (let i = 0; i < 5; i++, value = Math.floor(value / 128)) {
    if (bytes[at + i] < 128 !== (i === 4)) throw new Error("an address is not written in five bytes");
    bytes[at + i] = (value % 128) | (i < 4 ? 128 : 0);
  }
}

/** The functions, constants and uses that the linker noted in `module`. */
function linked(module) {
  const all = [...sections(module)].map((section) => {
    const read = new Reader(module, section.start);
    return { ...section, name: section.kind === 0 ? read.name() : "", start: read.at };
  });
  const custom = (name) => {
    const found = all.find((section) => section.name === name);
    if (!found) throw new Error(`the module has no section ${name}; tools/wasm-ld asks for it`);
    return found;
  };
  const symbols = [];
  const linking = custom("linking");
  const read = new Reader(module, linking.start);
  read.number(); // The version.
  while (read.at < linking.end) {
    const kind = read.byte();
    const end = read.number() + read.at;
    for (let count = kind === 8 ? read.number() : 0; count > 0; count--) {
      const [what, flags] = [read.byte(), read.number()];
      const absent = (flags & 0x10) !== 0;
      if (what === 1) {
        const name = read.name();
        // 0x200 is an address of the linker's own, such as the end of the constants.
        symbols.push(absent ? { what, name } : flags & 0x200 ? (read.number(), read.number(), read.number(), { what, name }) : { what, name, segment: read.number(), offset: read.number(), size: read.number() });
      } else if (what === 3) {
        read.number();
        symbols.push({ what });
      } else {
        const index = read.number();
        symbols.push({ what, index, name: !absent || flags & 0x40 ? read.name() : "" });
      }
    }
    read.at = end;
  }
  const uses = (name) => {
    const section = custom(name);
    const from = new Reader(module, section.start);
    const base = all[from.number()].start;
    return Array.from({ length: from.number() }, () => {
      const type = from.byte();
      const [at, index] = [base + from.number(), from.number()];
      return { type, at, index, addend: WITH_ADDEND.has(type) ? from.signed() : 0 };
    });
  };
  return { all, symbols, inCode: uses("reloc.CODE"), inData: uses("reloc.DATA") };
}

/** The start of each function's body, and the number of the first. */
function starts(module, all) {
  let functions = 0;
  const imports = new Reader(module, all.find(({ kind }) => kind === 2).start);
  for (let count = imports.number(); count > 0; count--) {
    imports.name(), imports.name();
    if (imports.byte() !== 0) throw new Error("the engine imports something other than functions");
    imports.number(), functions++;
  }
  const code = new Reader(module, all.find(({ kind }) => kind === 10).start);
  const at = Array.from({ length: code.number() }, () => {
    const length = code.number();
    code.at += length;
    return code.at - length;
  });
  return { first: functions, at };
}

/** Where the bytes of each data segment start in `module` and in memory. */
function segments(module, all) {
  const read = new Reader(module, all.find(({ kind }) => kind === 11).start);
  return Array.from({ length: read.number() }, () => {
    if (read.byte() !== 0 || read.byte() !== 0x41) throw new Error("a data segment is not at a constant address");
    const address = read.signed();
    read.byte(); // The end of the expression.
    const size = read.number();
    read.at += size;
    return { address, size, at: read.at - size };
  });
}

/**
 * How a constant at `address` may have to be aligned, which the linker does not say. The size of a type is
 * a multiple of its alignment.
 */
const alignment = (address, size) => Math.min(16, address & -address, size & -size || 16);

/**
 * Moves the constants in `module` so that those of each file are together, and returns it without what
 * the linker noted, with where in memory the constants of each file are.
 */
export function sorted(module) {
  module = Buffer.from(module);
  const { all, symbols, inCode, inData } = linked(module);
  const functions = starts(module, all);
  const data = segments(module, all);
  const names = new Map(symbols.filter(({ what, name }) => what === 0 && name).map(({ index, name }) => [index, name]));
  // The names of functions are unique but for local ones, whose number makes them so.
  const id = (index) => `${index}:${names.get(index)}`;

  // What uses what: functions by their number, and constants by the symbol that names them.
  const graph = new Map();
  const add = (from, to) => (graph.has(from) ? graph.get(from) : graph.set(from, new Set()).get(from)).add(to);
  for (let i = 0; i < functions.at.length; i++) graph.set(id(functions.first + i), new Set());
  const constant = (index) => `data ${index}`;
  const target = ({ type, index }) =>
    type === FUNCTION || type === TABLE || type === TABLE_I32 ? id(symbols[index].index) : WITH_ADDEND.has(type) ? constant(index) : null;
  let current = 0;
  for (const use of inCode) {
    while (current + 1 < functions.at.length && functions.at[current + 1] <= use.at) current++;
    const to = target(use);
    if (to) add(id(functions.first + current), to);
  }

  // Constants whose bytes overlap, as texts that end alike do, stay together.
  const placed = symbols.flatMap((symbol, index) => (symbol.what === 1 && symbol.size !== undefined ? [{ ...symbol, index }] : []))
    .filter(({ segment }) => segment < data.length)
    .sort((a, b) => a.segment - b.segment || a.offset - b.offset || b.size - a.size);
  const groups = [];
  for (const one of placed) {
    const last = groups.at(-1);
    if (last && last.segment === one.segment && one.offset < last.end) {
      last.end = Math.max(last.end, one.offset + one.size);
      last.members.push(one);
    } else groups.push({ segment: one.segment, start: one.offset, end: one.offset + one.size, members: [one] });
  }
  const groupAt = (address) => {
    const segment = data.findIndex((part) => address >= part.at && address < part.at + part.size);
    return groups.findLast((group) => group.segment === segment && group.start <= address - data[segment].at);
  };
  for (const group of groups) {
    for (const { index } of group.members) for (const other of group.members) add(constant(index), constant(other.index));
  }
  for (const use of inData) for (const { index } of groupAt(use.at).members) add(constant(index), target(use));

  const table = inData.concat(inCode).filter(({ type }) => type === TABLE || type === TABLE_I32).map(({ index }) => id(symbols[index].index));
  const exported = [];
  const exports = new Reader(module, all.find(({ kind }) => kind === 7).start);
  for (let count = exports.number(); count > 0; count--) {
    exports.name();
    if (exports.byte() === 0) exported.push(id(exports.number()));
    else exports.number();
  }
  const home = assign(graph, [...exported, ...table], (name) => name.slice(name.indexOf(":") + 1));

  // Only constants move, which are all in the first segment, and variables stay.
  const from = data[0];
  const fileOf = (group) => home.get(constant(group.members[0].index)) ?? "core";
  const moving = groups.filter(({ segment }) => segment === 0);
  const bytes = Buffer.alloc(from.size);
  const moved = new Map();
  const ranges = {};
  let at = 0;
  for (const file of FILES) {
    const start = at;
    // The most aligned go first, which leaves next to no gaps.
    const own = moving.filter((one) => fileOf(one) === file).map((group) => [group, alignment(from.address + group.start, group.end - group.start)]);
    for (const [group, align] of own.sort(([, a], [, b]) => b - a)) {
      at += (align - ((from.address + at) % align)) % align;
      module.copy(bytes, at, from.at + group.start, from.at + group.end);
      for (const { index } of group.members) moved.set(index, at - group.start);
      group.by = at - group.start;
      at += group.end - group.start;
    }
    ranges[file] = [from.address + start, from.address + at];
  }
  if (at > from.size) throw new Error(`the constants take ${at - from.size} bytes more once sorted`);
  for (const group of moving) module.fill(0, from.at + group.start, from.at + group.end);
  if (module.subarray(from.at, from.at + from.size).some((byte) => byte !== 0)) throw new Error("some constants have no name");

  // First the addresses inside constants, which move with them.
  const value = ({ index, addend }) => data[symbols[index].segment].address + symbols[index].offset + (moved.get(index) ?? 0) + addend;
  for (const use of inData) {
    if (use.type !== ADDRESS_I32) continue;
    const inFirst = use.at >= from.at && use.at < from.at + from.size;
    if (inFirst) bytes.writeUInt32LE(value(use), use.at - from.at + groupAt(use.at).by);
    else module.writeUInt32LE(value(use), use.at);
  }
  bytes.copy(module, from.at);
  for (const use of inCode) if (moved.has(use.index) && WITH_ADDEND.has(use.type)) overwrite(module, use.at, value(use));
  const kept = all.filter(({ name }) => name !== "linking" && !name.startsWith("reloc."));
  return { module: Buffer.concat([module.subarray(0, 8), ...kept.map((section) => module.subarray(section.at, section.end))]), ranges };
}
