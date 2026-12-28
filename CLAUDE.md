# AGENTS.md — ArteryDB contributor & agent rules

Binding rules for humans and AI agents. Read [ARCHITECTURE.md](ARCHITECTURE.md)
first: it says what each package owns and how they meet.
[docs/format.md](docs/format.md) is the on-disk format and
[docs/abi.md](docs/abi.md) the C ABI. The [README.md](README.md) is the product
goal.

## 0. Implementation design (`CODE_RULES.md`)

- **First Law — Fix the model, not the test.** When a change feels awkward,
  stop adding branches; rethink how the entities connect until the simple path
  is obvious.
- Follow all nine laws in [CODE_RULES.md](CODE_RULES.md) and pass its
  [self-check](CODE_RULES.md#mandatory-self-check) before finishing.

## 1. Mandatory local check gate

Run before declaring any work done:

```sh
just check
```

- `just check` is the mandatory gate for every change. `just full` covers
  release + smoke + safety before a release.
- There is no CI: local gates are binding. Never weaken a gate — no skipped
  checks, no suppressed lint warnings, no unreasoned allowances, no ignored
  failing tests.
- Supporting tools: `tools/check.sh`, `python3 -m pytest smoke/` (real use
  cases on LanceDB and ArteryDB, ~30 seconds), `python3 tools/soak.py --dir
  /tmp/soak` (mixed work, leaks and decay), and `python3 tools/platform_check.py`
  (Mac/Windows report). `blood check` and `blood lint pkg/` are fast; fix lint
  warnings (`unused_needs` advice on a function that still fails `Unsupported`
  goes away when you build it).

## 2. Toolchain, Wasm & Blood traps

- Toolchain: Blood `0.0.22`, pinned in [workspace.blood](workspace.blood).
  Blood is pre-alpha and breaks between releases, so upgrade it in a pull
  request of its own. Install with `tools/install-blood.sh` into `~/.blood`
  and add `~/.blood/bin` to `PATH`; run `blood pkg fetch` once per checkout.
- `package.lock` is generated: after changing a dependency run `blood pkg lock`.
- Blood is new and pre-alpha, so check rather than guess: `blood guide list`,
  `blood guide traps`, `blood map --sig 'std.sys.Fs*'`, `blood show --docs NAME`.
- Implementing `std.Ord` also needs `fn unordered(_a: Self) -> bool { false }`.
- There is no panic. For an impossible case write `assert false` and return
  some value.
- There is no cast from `[u8]` to `[f32]` or `[u32]`. Mapped data stays bytes:
  use `std.simd.f32x8.load(bytes, at)` and `std.bytes.load_u32_le(bytes, at)`.
- `from { .. }` goes on a trait's method, not on the impl's.
- `defer close(move x)?` keeps a linear value released when a later `?` fails.
- `@target_feature` is refused outside `std`, so one build cannot switch to
  AVX-512 at run time. `BLOOD_CPU=x86-64-v4` or `BLOOD_CPU=icelake-server`
  (adds VNNI) compiles a whole library for it.
- `f16` conversions do not link on WebAssembly: use `artery.kernel.f16_at` and
  `narrow_f16`. `fma` is an emulated call there, so write `a * b + c`.
- The browser package has to stay under 150 KB: `npm run build` in
  `bindings/wasm` prints its size. One `f32` or `f64` printed in a message adds
  16 KB of tables, so say what is wrong with it instead, and the first use of
  std's `sort` or `sort_by` adds 5 KB: `artery.core.sort` does not.
- That package keeps text search and rarely used code in files of their own:
  `DOORS` in `bindings/wasm/scripts/split.mjs` names the functions that begin
  each. Call `artery.core.need_text()?`, `need_extras()?` or `need_regex()?`
  before anything that reaches one, while the call has changed nothing yet, and
  add the call to `bindings/wasm/test/extras.test.ts`.
- `blood build` is what finds link errors like that one. `blood check` and
  native tests do not.

## 3. Code invariants

- **No comments** (`scripts/check-no-comments.sh`): allowed only minimal `///`
  pub docs, exported TS `/** ... */` JSDoc, line-1 `#!` shebang, and Markdown.
- **File size ceiling**: no file over 800 lines
  (`scripts/check-file-sizes.py`).
- **Package boundaries** (`scripts/check-boundaries.py`): stay in your package.
  If you need another package's public signature changed, or `artery.core` or
  `artery.format`, make that a small pull request of its own so other work can
  pick it up.
- Fail with `artery.core.Error`. Never trap on bytes read from disk or
  arguments from a caller. For an impossible case write `assert false` and
  return some value.
- Only `artery.storage` does I/O, through `std.sys.Fs`, with `needs` effects
  declared on the signature.
- A function that fails `Unsupported` is a contract waiting for a body. Replace
  the body, drop the `_` from its parameters, keep the signature and doc comment
  true.
- Status codes, section kinds, encoding tags and metric tags are permanent. Add,
  never renumber.

## 4. Determinism & verification invariants

- Tuned kernels are tested against `artery.kernel.scalar`, and graph search
  against `artery.core.flat_search`.
- Every durable operation in `artery.storage` has a power-loss sweep like the
  ones in `pkg/storage/storage_tests.blood`.
- Never edit or delete a table in `pkg/engine/samples`.
- The format of local tables is frozen: every later build opens the tables
  written since 25 December 2026. Changing a stored byte, or what it means,
  follows "Changing the format" in `docs/format.md`.

## 5. Working conventions

- PR/commit titles: `type(scope)!: lowercase description` (≤ 100 chars, no
  trailing period), verified by `scripts/check-pr-title.py`.
- Keep diffs scoped. Update [ARCHITECTURE.md](ARCHITECTURE.md) or package
  `README.md` files only when boundaries or guarantees change.

## 6. Documentation map

- [ARCHITECTURE.md](ARCHITECTURE.md): package ownership, boundaries, and data
  flows.
- [docs/format.md](docs/format.md): on-disk format and "Changing the format".
- [docs/abi.md](docs/abi.md): the C ABI.
- [docs/laws.md](docs/laws.md): whole-system engineering laws and gate matrix.
- [CODE_RULES.md](CODE_RULES.md): implementation design laws and self-check.
- [CONTRIBUTING.md](CONTRIBUTING.md),
  [.github/GOVERNANCE.md](.github/GOVERNANCE.md),
  [.github/SECURITY.md](.github/SECURITY.md), and per-package `README.md` files.

All `docs/` Markdown files must remain reachable from `README.md` or `AGENTS.md`
with valid links and `#anchors` (`scripts/check-docs.sh`).
