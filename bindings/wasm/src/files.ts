/**
 * The files the WebAssembly module sees. `pkg/webfs/webfs.blood` is the other side of `imports`: the
 * names, flags and error numbers here are shared with it.
 */

/** One file's bytes. */
export interface Blob {
  size(): number;
  /** Fills `into` from `at` and returns how much of it the file had. */
  read(at: number, into: Uint8Array): number;
  /** Writes all of `bytes`, leaving zeros between the old end and `at`. */
  write(at: number, bytes: Uint8Array): void;
  truncate(size: number): void;
  /** Returns once everything written is on stable storage. */
  flush(): void;
}

/**
 * Where files are kept. Paths are absolute and normal. `create`, `rename` and `remove` are durable
 * when they return, and a crash leaves each of them done or not done.
 */
export interface Store {
  readonly files: Map<string, Blob>;
  create(path: string): Blob;
  /** Moves `from` over whatever is at `to`. */
  rename(from: string, to: string): void;
  remove(path: string): void;
  /** Called when a removed or replaced file is no longer open. */
  recycle(blob: Blob): void;
  /** Called between engine calls, where waiting is possible. */
  prepare(): Promise<void>;
  close(): void;
}

/** A failure with a number the engine understands. */
export class FileError extends Error {
  constructor(readonly code: number) {
    super(`file error ${code}`);
  }
}

export const NOT_FOUND = -1;
export const EXISTS = -2;
export const NOT_DIR = -3;
export const IS_DIR = -4;
export const NOT_EMPTY = -5;
export const INVALID = -6;
export const WOULD_BLOCK = -7;
export const NO_SPACE = -8;
export const BAD_FD = -9;
export const IO = -10;

const READ = 1;
const WRITE = 2;
const CREATE = 4;
const NEW = 8;
const TRUNCATE = 16;
const APPEND = 32;

const UNLOCKED = 0;
const SHARED = 1;
const EXCLUSIVE = 2;

interface Open {
  blob: Blob;
  flags: number;
  cursor: number;
  lock: number;
}

/** `path` made absolute, without `.`, `..` or doubled slashes. */
export function normal(path: string): string {
  const parts: string[] = [];
  for (const part of path.split("/")) {
    if (part === "..") parts.pop();
    else if (part !== "" && part !== ".") parts.push(part);
  }
  return `/${parts.join("/")}`;
}

const parent = (path: string): string => path.slice(0, path.lastIndexOf("/")) || "/";

/**
 * Directories, descriptors and locks, over a store that knows only files. So a directory that is still
 * empty when the page closes is gone, which to the engine is the same as one it never made.
 */
export class FileSystem {
  private readonly dirs = new Set<string>(["/"]);
  private readonly open = new Map<number, Open>();
  private nextFd = 3;

  constructor(readonly store: Store) {
    for (const path of store.files.keys()) {
      for (let dir = parent(path); dir !== "/"; dir = parent(dir)) this.dirs.add(dir);
    }
  }

  openFile(path: string, flags: number): number {
    if (this.dirs.has(path)) throw new FileError(IS_DIR);
    this.needParent(path);
    let blob = this.store.files.get(path);
    if (blob && flags & NEW) throw new FileError(EXISTS);
    if (!blob) {
      if (!(flags & CREATE)) throw new FileError(NOT_FOUND);
      blob = this.store.create(path);
    } else if (flags & TRUNCATE) {
      blob.truncate(0);
    }
    const fd = this.nextFd++;
    this.open.set(fd, { blob, flags, cursor: 0, lock: UNLOCKED });
    return fd;
  }

  close(fd: number): void {
    const { blob } = this.at(fd);
    this.open.delete(fd);
    this.recycle(blob);
  }

  /** Closes every descriptor, as the end of a process would. */
  closeAll(): void {
    for (const fd of [...this.open.keys()]) this.close(fd);
  }

  read(fd: number, at: number, into: Uint8Array): number {
    const file = this.at(fd, READ);
    const got = file.blob.read(at < 0 ? file.cursor : at, into);
    if (at < 0) file.cursor += got;
    return got;
  }

  write(fd: number, at: number, bytes: Uint8Array): number {
    const file = this.at(fd, WRITE);
    const appends = (file.flags & APPEND) !== 0;
    if (appends && at >= 0) throw new FileError(INVALID);
    const from = appends ? file.blob.size() : at < 0 ? file.cursor : at;
    file.blob.write(from, bytes);
    if (at < 0) file.cursor = from + bytes.length;
    return bytes.length;
  }

  size(fd: number): number {
    return this.at(fd).blob.size();
  }

  truncate(fd: number, size: number): void {
    this.at(fd, WRITE).blob.truncate(size);
  }

  sync(fd: number): void {
    this.at(fd).blob.flush();
  }

  lock(fd: number, mode: number): void {
    const file = this.at(fd);
    if (mode !== UNLOCKED) {
      for (const other of this.open.values()) {
        const clash = other.lock === EXCLUSIVE || (mode === EXCLUSIVE && other.lock === SHARED);
        if (other !== file && other.blob === file.blob && clash) throw new FileError(WOULD_BLOCK);
      }
    }
    file.lock = mode;
  }

  /** 0 for a file and 1 for a directory. */
  kind(path: string): number {
    if (this.dirs.has(path)) return 1;
    if (this.store.files.has(path)) return 0;
    this.needParent(path);
    throw new FileError(NOT_FOUND);
  }

  mkdir(path: string): void {
    if (this.dirs.has(path) || this.store.files.has(path)) throw new FileError(EXISTS);
    this.needParent(path);
    this.dirs.add(path);
  }

  remove(path: string): void {
    if (this.dirs.has(path)) {
      if (path === "/" || this.list(path).length > 0) throw new FileError(NOT_EMPTY);
      this.dirs.delete(path);
      return;
    }
    const blob = this.store.files.get(path);
    if (!blob) throw new FileError(NOT_FOUND);
    this.store.remove(path);
    this.recycle(blob);
  }

  rename(from: string, to: string): void {
    if (this.dirs.has(from)) return this.renameDir(from, to);
    if (!this.store.files.has(from)) throw new FileError(NOT_FOUND);
    if (this.dirs.has(to)) throw new FileError(IS_DIR);
    this.needParent(to);
    if (from === to) return;
    const replaced = this.store.files.get(to);
    this.store.rename(from, to);
    if (replaced) this.recycle(replaced);
  }

  /** Entries of a directory, each `f` or `d` followed by the name. */
  list(path: string): string[] {
    if (!this.dirs.has(path)) throw new FileError(this.kind(path) === 0 ? NOT_DIR : NOT_FOUND);
    const names: string[] = [];
    for (const dir of this.dirs) if (dir !== "/" && parent(dir) === path) names.push(`d${dir.slice(dir.lastIndexOf("/") + 1)}`);
    for (const file of this.store.files.keys()) if (parent(file) === path) names.push(`f${file.slice(file.lastIndexOf("/") + 1)}`);
    return names;
  }

  /** The store moves one file at a time, so only an empty directory can move whole. */
  private renameDir(from: string, to: string): void {
    if (this.list(from).length > 0) throw new FileError(INVALID);
    this.mkdir(to);
    this.dirs.delete(from);
  }

  private needParent(path: string): void {
    const dir = parent(path);
    if (!this.dirs.has(dir)) throw new FileError(this.store.files.has(dir) ? NOT_DIR : NOT_FOUND);
  }

  private at(fd: number, need = 0): Open {
    const file = this.open.get(fd);
    if (!file || (file.flags & need) !== need) throw new FileError(BAD_FD);
    return file;
  }

  /** Gives a file's space back once no name and no descriptor leads to it. */
  private recycle(blob: Blob): void {
    for (const file of this.open.values()) if (file.blob === blob) return;
    for (const named of this.store.files.values()) if (named === blob) return;
    this.store.recycle(blob);
  }
}

/** The functions the module imports, reading its memory through `memory`. */
export function imports(fs: FileSystem, memory: () => WebAssembly.Memory): Record<string, (...args: number[]) => number> {
  const bytes = (at: number, length: number): Uint8Array => new Uint8Array(memory().buffer, at >>> 0, length >>> 0);
  const path = (at: number, length: number): string => normal(new TextDecoder().decode(bytes(at, length)));
  const guard = (run: (...args: number[]) => number | void) => (...args: number[]): number => {
    try {
      return run(...args) ?? 0;
    } catch (error) {
      if (error instanceof FileError) return error.code;
      return (error as Error | undefined)?.name === "QuotaExceededError" ? NO_SPACE : IO;
    }
  };
  const all: Record<string, (...args: number[]) => number | void> = {
    artery_fs_open: (at, length, flags) => fs.openFile(path(at!, length!), flags!),
    artery_fs_close: (fd) => fs.close(fd!),
    artery_fs_read: (fd, from, at, length) => fs.read(fd!, from!, bytes(at!, length!)),
    artery_fs_write: (fd, from, at, length) => fs.write(fd!, from!, bytes(at!, length!)),
    artery_fs_size: (fd) => fs.size(fd!),
    artery_fs_truncate: (fd, size) => fs.truncate(fd!, size!),
    artery_fs_sync: (fd) => fs.sync(fd!),
    artery_fs_lock: (fd, mode) => fs.lock(fd!, mode!),
    artery_fs_kind: (at, length) => fs.kind(path(at!, length!)),
    artery_fs_remove: (at, length) => fs.remove(path(at!, length!)),
    artery_fs_rename: (from, fromLength, to, toLength) => fs.rename(path(from!, fromLength!), path(to!, toLength!)),
    artery_fs_mkdir: (at, length) => fs.mkdir(path(at!, length!)),
    artery_fs_list: (at, length, into, room) => {
      const all = new TextEncoder().encode(fs.list(path(at!, length!)).map((name) => `${name}\0`).join(""));
      if (all.length <= room! >>> 0) bytes(into!, all.length).set(all);
      return all.length;
    },
  };
  return Object.fromEntries(Object.entries(all).map(([name, run]) => [name, guard(run)]));
}
