# artery.capi

`artery.capi` exposes the stable C ABI defined in `docs/abi.md` and is the root of the shared library
and WebAssembly module loaded by the Python, Node, and browser bindings. It translates handles, Arrow
IPC streams, and JSON options at the boundary while delegating table work to `artery.engine`, with
exported signatures and status codes versioned by `ABI_VERSION`.

## Entry points

- `package.blood` — manifest exporting `artery_*`, linking `shim.c`, and building `.so`/Wasm roots.
- `capi.blood` — `ABI_VERSION`, handle tables, status codes, error handling, and call execution.
- `exports.blood` — exported C ABI entry points and internal shim entry points.
- `pool.blood` — per-handle table pool, read/write/build lanes, auto-optimize scheduling, fork guard.
- `arrow_in.blood`, `arrow_out.blood` — Arrow IPC streams to and from `artery.core.Batch`.
- `lists.blood` — Arrow list and map arrays between columnar buffers and per-row cell layout.
- `flat.blood` — bounds-checked FlatBuffers reader and writer for Arrow message metadata.
- `options.blood` — strict JSON parsing for database and query options defined in `docs/abi.md`.
- `shim.c` — freestanding C shim for thread-local errors, lock/lane state, addresses, CPU checks.

## Tests

- `capi_tests.blood` covers Arrow round-trips, type mappings, option validation, and handle behavior.

```sh
blood test pkg/capi/
```

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries) and
[docs/abi.md](../../docs/abi.md)
