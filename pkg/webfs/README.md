# artery.webfs

Implements `std.sys.Fs` for the WebAssembly module over imported JavaScript functions in
`bindings/wasm/src/files.ts`, keeping files in memory or in the browser's private file system. It
owns no storage policy and runs only under Wasm; every operation crosses the `env` import contract.

## Entry points

- `package.blood` — declares `artery.webfs`, its `.Fs` capability, and the `artery_fs_*` FFI symbols.
- `imports.txt` — linker allowlist for the imported `artery_fs_*` functions.
- `webfs.blood` — the `Host` extern service and `OpenHow`/error-code mapping for all imported calls.
- `webfs.blood` — `WebFs: std.sys.Fs` layer, chunked read/write/list helpers, atomic `save` (temp, sync, rename), and copy-on-map semantics.

## Tests

```sh
blood test pkg/webfs/
```

There are no package-local `*_tests.blood` files; the paired JavaScript side is exercised by
`bindings/wasm/test/files.test.ts` and the Wasm binding suite.

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries) and
[docs/format.md](../../docs/format.md)
