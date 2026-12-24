/**
 * The part of FlatBuffers that Arrow messages need. Arrow's own package is larger than the whole
 * engine, so it is loaded only by callers who ask for Arrow objects.
 */

/** A value to place in a table: its size, and how to write it. `undefined` leaves the default. */
type Slot = { size: number; write: (at: number) => void } | undefined;

/** Builds back to front, as FlatBuffers does. A `Ref` is a distance from the end of the buffer. */
export type Ref = number;

export class Builder {
  private bytes = new Uint8Array(1024);
  private view = new DataView(this.bytes.buffer);
  private used = 0;
  private widest = 1;

  private reserve(size: number): number {
    if (this.used + size > this.bytes.length) {
      const grown = new Uint8Array(Math.max(this.bytes.length * 2, this.used + size));
      grown.set(this.bytes, grown.length - this.bytes.length);
      this.bytes = grown;
      this.view = new DataView(grown.buffer);
    }
    this.used += size;
    return this.bytes.length - this.used;
  }

  /** Pads so that after `size` more bytes the position is a multiple of `to`. */
  private align(to: number, size = 0): void {
    this.widest = Math.max(this.widest, to);
    const pad = (to - ((this.used + size) % to)) % to;
    const at = this.reserve(pad);
    this.bytes.fill(0, at, at + pad);
  }

  i8 = (value: number): Slot => ({ size: 1, write: (at) => this.view.setInt8(at, value) });
  i16 = (value: number): Slot => ({ size: 2, write: (at) => this.view.setInt16(at, value, true) });
  i32 = (value: number): Slot => ({ size: 4, write: (at) => this.view.setInt32(at, value, true) });
  i64 = (value: number): Slot => ({ size: 8, write: (at) => this.view.setBigInt64(at, BigInt(value), true) });
  ref = (to: Ref): Slot => ({
    size: 4,
    write: (at) => this.view.setInt32(at, to === 0 ? 0 : this.bytes.length - at - to, true),
  });

  string(text: string): Ref {
    const utf8 = new TextEncoder().encode(text);
    this.align(4, utf8.length + 1);
    let at = this.reserve(utf8.length + 1);
    this.bytes.set(utf8, at);
    this.bytes[at + utf8.length] = 0;
    at = this.reserve(4);
    this.view.setInt32(at, utf8.length, true);
    return this.used;
  }

  refs(items: Ref[]): Ref {
    this.align(4, items.length * 4);
    for (let i = items.length - 1; i >= 0; i--) this.ref(items[i]!)!.write(this.reserve(4));
    this.view.setInt32(this.reserve(4), items.length, true);
    return this.used;
  }

  /** A vector of structs that are each two 64-bit integers, which is all Arrow has. */
  pairs(items: [number, number][]): Ref {
    this.align(8, items.length * 16);
    for (let i = items.length - 1; i >= 0; i--) {
      const at = this.reserve(16);
      this.view.setBigInt64(at, BigInt(items[i]![0]), true);
      this.view.setBigInt64(at + 8, BigInt(items[i]![1]), true);
    }
    this.view.setInt32(this.reserve(4), items.length, true);
    return this.used;
  }

  table(slots: Slot[]): Ref {
    const start = this.used;
    const ends = slots.map((slot) => {
      if (!slot) return 0;
      this.align(slot.size, slot.size);
      slot.write(this.reserve(slot.size));
      return this.used;
    });
    this.align(4, 4);
    this.reserve(4);
    const table = this.used;
    const length = 4 + slots.length * 2;
    this.align(2, length);
    const vtable = this.reserve(length);
    this.view.setUint16(vtable, length, true);
    this.view.setUint16(vtable + 2, table - start, true);
    ends.forEach((end, i) => this.view.setUint16(vtable + 4 + i * 2, end === 0 ? 0 : table - end, true));
    // Growing moves everything, so find the table again from the end.
    this.view.setInt32(this.bytes.length - table, this.used - table, true);
    return table;
  }

  finish(root: Ref): Uint8Array {
    this.align(Math.max(this.widest, 8), 4);
    this.ref(root)!.write(this.reserve(4));
    return this.bytes.subarray(this.bytes.length - this.used);
  }
}

/** Reads one table. Positions are absolute within `view`. */
export class Reader {
  constructor(private readonly view: DataView, private readonly at: number) {}

  static root(view: DataView, at: number): Reader {
    return new Reader(view, at + view.getInt32(at, true));
  }

  private slot(index: number): number {
    const vtable = this.at - this.view.getInt32(this.at, true);
    const offset = 4 + index * 2;
    const found = offset < this.view.getUint16(vtable, true) ? this.view.getUint16(vtable + offset, true) : 0;
    return found === 0 ? 0 : this.at + found;
  }

  i8(index: number): number {
    const at = this.slot(index);
    return at === 0 ? 0 : this.view.getInt8(at);
  }
  i16(index: number): number {
    const at = this.slot(index);
    return at === 0 ? 0 : this.view.getInt16(at, true);
  }
  i32(index: number): number {
    const at = this.slot(index);
    return at === 0 ? 0 : this.view.getInt32(at, true);
  }
  i64(index: number): number {
    const at = this.slot(index);
    return at === 0 ? 0 : Number(this.view.getBigInt64(at, true));
  }
  table(index: number): Reader | null {
    const at = this.slot(index);
    return at === 0 ? null : Reader.root(this.view, at);
  }
  string(index: number): string {
    const at = this.slot(index);
    if (at === 0) return "";
    const start = at + this.view.getInt32(at, true);
    const length = this.view.getInt32(start, true);
    return new TextDecoder("utf-8", { ignoreBOM: true }).decode(new Uint8Array(this.view.buffer, this.view.byteOffset + start + 4, length));
  }
  tables(index: number): Reader[] {
    const [start, length] = this.vector(index);
    return Array.from({ length }, (_, i) => Reader.root(this.view, start + i * 4));
  }
  pairs(index: number): [number, number][] {
    const [start, length] = this.vector(index);
    return Array.from({ length }, (_, i) => [
      Number(this.view.getBigInt64(start + i * 16, true)),
      Number(this.view.getBigInt64(start + i * 16 + 8, true)),
    ]);
  }
  private vector(index: number): [number, number] {
    const at = this.slot(index);
    if (at === 0) return [0, 0];
    const start = at + this.view.getInt32(at, true);
    return [start + 4, this.view.getInt32(start, true)];
  }
}
