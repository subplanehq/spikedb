# ArteryDB Engineering Laws

Whole-system invariants for ArteryDB, paired with the local gates that enforce
them. These are not style preferences: each law names a failure mode the engine
refuses to ship with, and `just check` runs every gate before a change lands.

> **Meta-law:** A law without a local gate is a wish. Every law forbids something
> tempting and maps to a check that `just check` runs.

## 1. The 12 Laws

### I. Storage & Durability

1. **Immutable segments, crash-safe WAL.**
   Published segments are immutable bytes. Every mutation is logged to the WAL
   and flushed before the call returns; publishing is one atomic replace of the
   manifest head (`CURRENT` or `BRANCH-<name>`). Old versions and branches share
   segments without copying or rewriting them.
   *Forbids:* in-place segment mutation, unlogged writes, and partial publishes
   that leave a reader guessing which state is current.

2. **`std.sys.Fs` is the only door to I/O.**
   Only `artery.storage` performs I/O. It goes through `std.sys.Fs`, declares the
   `needs` effects on its signatures, and contains native S3 over `http.Client`
   in the same package. WebAssembly reaches storage through `artery.webfs`. Every
   other package is a pure function of values and borrowed bytes.
   *Forbids:* filesystem calls, network calls, or wall-clock reads in
   `artery.core`, `artery.format`, kernels, indexes, filtering, or fusion; hidden
   I/O not named by a signature.

3. **Every durable operation survives power loss.**
   Each durable operation has a power-loss sweep: simulated filesystem tests kill
   the write at every step, and `tests/safety` preloads `disk.c` to kill live
   Python and Node sessions at any file change and rebuild the possible crash
   images. Recovery leaves one complete published state and repairs abandoned
   writers.
   *Forbids:* durability claims tested only on clean shutdown, multi-file
   sequences with no crash point, and writes that rely on process grace.

4. **Format tags are permanent.**
   Status codes, section kinds, encoding tags, and metric tags are append-only,
   permanent identifiers. Changing a stored byte or its meaning follows
   "Changing the format" in `docs/format.md`, with an upgrade path for older
   tables. Add, never renumber.
   *Forbids:* renumbering or reusing a tag, silently reinterpreting existing
   bytes, and format changes that bypass the documented upgrade path.

### II. Correctness & Determinism

5. **Fast paths prove themselves against dumb oracles.**
   Tuned SIMD kernels are tested bit-for-bit against `artery.kernel.scalar`.
   Graph search is tested against `artery.core.flat_search`. An approximation
   such as vector codes may only nominate candidates; exact scoring decides the
   answer. The oracle never shares the engine's shortcuts.
   *Forbids:* index-only semantics, testing an engine only against itself,
   "close enough" rankings, and approximate shortcuts that silently change
   results.

6. **Deterministic answers by construction.**
   Ties break to the lower row or document id, and NaN sorts last. The same table
   bytes and the same query return the same order across CPU flags, SIMD paths,
   thread counts, and Python, Node, or Wasm bindings.
   *Forbids:* unordered iteration in outputs, wall-clock or thread-scheduling
   dependence, and floating-point drift that changes tie-breaking or rank order.

7. **Regression samples are immutable evidence.**
   Every table under `pkg/engine/samples` is frozen evidence from a released
   format. Never edit or delete one to make a test pass; new behavior is tested
   against a new sample and older formats are handled by `upgrade.blood`.
   *Forbids:* rewriting golden tables, deleting failing fixtures, and weakening a
   sample test instead of fixing the model.

### III. Execution & Footprint

8. **Open is zero-copy.**
   Indexes and segments are built into bytes and opened from borrowed bytes.
   Opening maps the file and hydrates pages lazily, copying nothing; the same
   code serves a mapped native file, an object-store cache mirror, and a Wasm
   buffer.
   *Forbids:* eager deserialization on open, full-table copies on the hot path,
   and per-binding storage layouts that drift from `docs/format.md`.

9. **The browser bundle stays under 150 KB.**
   The gzipped Wasm package stays below 150 KB. Rare paths—text search, extras,
   regular expressions—live behind `DOORS` in
   `bindings/wasm/scripts/split.mjs`, and the engine calls `need_text`,
   `need_extras`, or `need_regex` before reaching them, while the call has
   changed nothing. Every new door call has a test in `extras.test.ts`, and
   `blood build` verifies the links.
   *Forbids:* regressing the size budget, importing split code without its door
   check, printing raw floats in error messages, and using `std` sort tables where
   `artery.core.sort` exists.

10. **Fail loud with `artery.core.Error`.**
    Invalid caller input, corrupt headers, bad handles, and impossible states
    become typed `artery.core.Error` values. Log, manifest, and segment headers
    are checked on open; `Table.verify()` checks every section; C ABI handles are
    validated in `std.hot`. A trap is never an error path.
    *Forbids:* trapping or panicking on bytes read from disk or arguments from a
    caller, sentinel or empty results masking failure, and swallowed errors in
    bindings.

### IV. Interface & Craft

11. **Drop-in LanceDB compatibility across every binding.**
    Python, Node, and WebAssembly mirror the LanceDB client API—`connect`,
    `create_table`, `openTable`, `search`, `where`, `limit`, versions, branches,
    and rerankers—so migration is one import line. Differences are listed in the
    binding READMEs, not discovered at runtime.
    *Forbids:* renaming or bending LanceDB nouns and verbs, per-binding dialect
    flags, and undocumented divergence from the parity surface.

12. **Pure core, minimal surface, quiet code.**
    Core packages take values and return values with zero I/O. Documentation is
    the README, `ARCHITECTURE.md`, `docs/format.md`, and `docs/abi.md`; code
    explains itself through names, types, and tests, with zero non-doc comments
    beyond minimal `///` pub docs and exported TypeScript JSDoc.
    *Forbids:* I/O or mock filesystems inside pure packages, speculative
    frameworks, sprawling prose docs, and inline comments standing in for clear
    code.

## Gate Matrix

| # | Law | Enforced by (`just` recipe / suite) |
|---|---|---|
| 1 | Immutable segments, crash-safe WAL | `just blood-test` → `pkg/storage/storage_tests.blood`, `pkg/storage/log_tests.blood`, `pkg/engine/versions_tests.blood` |
| 2 | `std.sys.Fs`-only I/O in `artery.storage` | `just boundaries`, `just blood-check`, `just blood-lint` → `scripts/check-boundaries.py`, `pkg/storage/storage_tests.blood` |
| 3 | Every durable operation survives power loss | `just safety` → `pkg/storage/crash_tests.blood`, `pkg/storage/protocol_tests.blood`, `tests/safety/test_safety.py` |
| 4 | Format tags are permanent | `just blood-test` → `pkg/format/format_tests.blood`, `pkg/engine/sample_tests.blood`, `pkg/engine/upgrade_tests.blood` |
| 5 | Fast paths match dumb oracles | `just blood-test` → `pkg/kernel/kernel_tests.blood` (vs `artery.kernel.scalar`), `pkg/graph/graph_tests.blood` (vs `artery.core.flat_search`) |
| 6 | Deterministic tie-breaking and NaN-last | `just blood-test`, `just wasm-test` → `pkg/core/core_tests.blood`, `pkg/graph/graph_tests.blood`, `pkg/engine/engine_tests.blood`, `bindings/wasm/test/wasm.test.ts` |
| 7 | Immutable regression samples | `just blood-test` → `pkg/engine/sample_tests.blood` (plus review against `docs/format.md`) |
| 8 | Zero-copy mmap opens | `just blood-test` → `pkg/storage/table_tests.blood`, `pkg/format/format_tests.blood`, `pkg/engine/engine_tests.blood` |
| 9 | Wasm bundle under 150 KB with `DOORS` splits | `just wasm-test` → `bindings/wasm` `npm run build` (prints size), `bindings/wasm/test/extras.test.ts`, `bindings/wasm/test/wasm.test.ts` |
| 10 | Fail loud with `artery.core.Error` | `just blood-test`, `just python-test` → `pkg/core/core_tests.blood`, `pkg/capi/capi_tests.blood`, `pkg/engine/engine_tests.blood`, `bindings/python/tests/test_bad_input.py` |
| 11 | Drop-in LanceDB compatibility everywhere | `just python-test`, `just node-test`, `just wasm-test`, `just smoke` → `bindings/python/tests/test_lancedb_parity.py`, `bindings/python/tests/test_lancedb_phase*.py`, `bindings/node/test/node.test.ts`, `bindings/wasm/test/wasm.test.ts`, `smoke/` |
| 12 | Pure core, minimal docs, zero non-doc comments | `just lint` → `lint-comments` (`scripts/check-no-comments.sh`), `boundaries` (`scripts/check-boundaries.py`), `file-sizes` (`scripts/check-file-sizes.py`), `docs` (`scripts/check-docs.sh`) |
