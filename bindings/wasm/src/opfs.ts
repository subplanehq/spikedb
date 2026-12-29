import { ArteryError } from "../../node/src/api/errors.js";
import { type Blob, FileError, NO_SPACE, type Store } from "./files.js";

interface SyncHandle {
  read(into: Uint8Array, options: { at: number }): number;
  write(bytes: Uint8Array, options: { at: number }): number;
  truncate(size: number): void;
  getSize(): number;
  flush(): void;
  close(): void;
}

const SLOT = 4096;
const DATA = SLOT * 2;
const MAGIC = 0x4c4f4f50;
const FIXED = 24;
const READY = 16;

class PoolFile implements Blob {
  path: string | null = null;
  change = 0;
  readonly usable: boolean;
  private slot = 1;

  constructor(readonly handle: SyncHandle) {
    let found = handle.getSize() === 0;
    for (const slot of [0, 1]) {
      const data = this.readSlot(slot);
      if (!data) continue;
      found = true;
      if (data.change > this.change) Object.assign(this, data, { slot });
    }
    this.usable = found;
  }

  assign(path: string | null, change: number): void {
    const text = new TextEncoder().encode(path ?? "");
    if (text.length > SLOT - FIXED) throw new FileError(NO_SPACE);
    const slot = new Uint8Array(FIXED + text.length);
    const view = new DataView(slot.buffer);
    view.setUint32(0, MAGIC, true);
    view.setFloat64(8, change, true);
    view.setUint32(16, text.length, true);
    slot.set(text, FIXED);
    view.setUint32(4, checksum(slot), true);
    const next = 1 - this.slot;
    writeAll(this.handle, slot, next * SLOT);
    this.handle["flush"]();
    this.slot = next;
    this.path = path;
    this.change = change;
  }

  private readSlot(slot: number): { path: string | null; change: number } | null {
    const bytes = new Uint8Array(SLOT);
    if (this.handle["read"](bytes, { at: slot * SLOT }) < FIXED) return null;
    const view = new DataView(bytes.buffer);
    const length = view.getUint32(16, true);
    if (view.getUint32(0, true) !== MAGIC || length > SLOT - FIXED) return null;
    const used = bytes.slice(0, FIXED + length);
    new DataView(used.buffer).setUint32(4, 0, true);
    if (checksum(used) !== view.getUint32(4, true)) return null;
    const path = length === 0 ? null : new TextDecoder().decode(used.subarray(FIXED));
    return { path, change: view.getFloat64(8, true) };
  }

  size(): number {
    return Math.max(this.handle.getSize() - DATA, 0);
  }
  read(at: number, into: Uint8Array): number {
    return at >= this.size() ? 0 : this.handle["read"](into, { at: at + DATA });
  }
  write(at: number, bytes: Uint8Array): void {
    writeAll(this.handle, bytes, at + DATA);
  }
  truncate(size: number): void {
    this.handle["truncate"](size + DATA);
  }
  flush(): void {
    this.handle["flush"]();
  }
}

function writeAll(handle: SyncHandle, bytes: Uint8Array, at: number): void {
  if (handle.write(bytes, { at }) !== bytes.length) throw new FileError(NO_SPACE);
}

function checksum(bytes: Uint8Array): number {
  let hash = 0x811c9dc5;
  for (const byte of bytes) hash = Math.imul(hash ^ byte, 0x01000193) >>> 0;
  return hash;
}

/**
 * Files in the browser's private file system, which survive a reload. Browsers allow this only in a
 * dedicated worker, and only for one worker at a time.
 */
export class BrowserStorage implements Store {
  readonly files = new Map<string, PoolFile>();
  private readonly free: PoolFile[] = [];
  private change = 0;
  private count = 0;

  private constructor(private readonly dir: FileSystemDirectoryHandle) {}

  static async open(name = "arterydb"): Promise<BrowserStorage> {
    if (typeof name !== "string" || !/^[^\\/]+$/.test(name) || name === "." || name.includes("..")) {
      throw new ArteryError("Invalid", "Bad storage name");
    }
    const supported = typeof FileSystemFileHandle !== "undefined" && "createSyncAccessHandle" in FileSystemFileHandle.prototype;
    if (!supported) {
      throw new ArteryError("Unsupported", "Browsers let only a dedicated worker keep a database: open it in one");
    }
    const root = await navigator.storage.getDirectory();
    const storage = new BrowserStorage(await root.getDirectoryHandle(name, { create: true }));
    try {
      await storage.load();
      await storage.prepare();
    } catch (error) {
      storage.close();
      throw error;
    }
    return storage;
  }

  private async load(): Promise<void> {
    const names: string[] = [];
    for await (const name of (this.dir as unknown as { keys(): AsyncIterable<string> }).keys()) names.push(name);
    const found: PoolFile[] = [];
    for (const name of names) {
      const id = +name;
      if (!/^\d+$/.test(name) || !Number.isSafeInteger(id)) continue;
      this.count = Math.max(this.count, id + 1);
      const file = await this.openOne(name);
      if (!file.usable) {
        file.handle.close();
        continue;
      }
      found.push(file);
    }
    this.free.length = 0;
    for (const file of found.sort((a, b) => b.change - a.change)) {
      this.change = Math.max(this.change, file.change);
      if (file.path !== null && !this.files.has(file.path)) this.files.set(file.path, file);
      else this.free.push(file);
    }
    for (const file of this.free) {
      if (file.path !== null) file.assign(null, ++this.change);
      file.truncate(0);
    }
  }

  private async openOne(name: string): Promise<PoolFile> {
    const file = await this.dir.getFileHandle(name, { create: true });
    try {
      const open = (file as unknown as { createSyncAccessHandle(): Promise<SyncHandle> }).createSyncAccessHandle();
      return new PoolFile(await open);
    } catch (error) {
      if ((error as Error).name !== "NoModificationAllowedError") throw error;
      throw new ArteryError("Locked", "Another tab or worker has this storage open");
    }
  }

  async prepare(): Promise<void> {
    while (this.free.length < READY) this.free.push(await this.openOne(String(this.count++)));
  }

  create(path: string): Blob {
    const file = this.free.pop();
    if (!file) throw new FileError(NO_SPACE);
    try {
      file.assign(path, ++this.change);
    } catch (error) {
      this.free.push(file);
      throw error;
    }
    this.files.set(path, file);
    return file;
  }

  rename(from: string, to: string): void {
    const file = this.files.get(from)!;
    const replaced = this.files.get(to);
    file.assign(to, ++this.change);
    this.files.delete(from);
    this.files.set(to, file);
    replaced?.assign(null, ++this.change);
  }

  remove(path: string): void {
    this.files.get(path)!.assign(null, ++this.change);
    this.files.delete(path);
  }

  recycle(blob: Blob): void {
    const file = blob as PoolFile;
    if (file.path !== null) file.assign(null, ++this.change);
    file.truncate(0);
    this.free.push(file);
  }

  close(): void {
    for (const file of [...this.files.values(), ...this.free]) file.handle.close();
    this.files.clear();
    this.free.length = 0;
  }
}
