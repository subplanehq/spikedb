import { type Blob, normal, type Store } from "./files.js";

class MemoryBlob implements Blob {
  private length: number;
  constructor(private bytes = new Uint8Array(0)) {
    this.length = bytes.length;
  }
  size(): number {
    return this.length;
  }
  view(): Uint8Array {
    return this.bytes.subarray(0, this.length);
  }
  read(at: number, into: Uint8Array): number {
    const part = this.bytes.subarray(Math.min(at, this.length), Math.min(at + into.length, this.length));
    into.set(part);
    return part.length;
  }
  write(at: number, bytes: Uint8Array): void {
    const end = at + bytes.length;
    if (end > this.bytes.length) this.grow(Math.max(end, this.bytes.length * 2));
    this.bytes.set(bytes, at);
    this.length = Math.max(this.length, end);
  }
  truncate(size: number): void {
    if (size > this.bytes.length) this.grow(size);
    // Clear what is cut off, since a later write past the end must leave zeros behind it.
    this.bytes.fill(0, size, this.length);
    this.length = size;
  }
  flush(): void {}
  private grow(room: number): void {
    const grown = new Uint8Array(room);
    grown.set(this.view());
    this.bytes = grown;
  }
}

/**
 * Files in memory, gone with the page. `write` and `files` move a database in and out, for instance
 * one built on a server and sent to the browser.
 */
export class MemoryStorage implements Store {
  /** @internal */
  readonly files = new Map<string, MemoryBlob>();

  /** Puts a file at `path`, such as `my_db/docs.artery/manifest`. Do it before connecting. */
  write(path: string, bytes: Uint8Array): void {
    this.files.set(normal(path), new MemoryBlob(bytes.slice()));
  }

  /** A copy of every file, by path. */
  entries(): Map<string, Uint8Array> {
    return new Map([...this.files].map(([path, blob]) => [path, blob.view().slice()]));
  }

  /** @internal */
  create(path: string): Blob {
    const blob = new MemoryBlob();
    this.files.set(path, blob);
    return blob;
  }
  /** @internal */
  rename(from: string, to: string): void {
    this.files.set(to, this.files.get(from)!);
    this.files.delete(from);
  }
  /** @internal */
  remove(path: string): void {
    this.files.delete(path);
  }
  /** @internal */
  recycle(): void {}
  /** @internal */
  async prepare(): Promise<void> {}
  /** @internal */
  close(): void {}
}
