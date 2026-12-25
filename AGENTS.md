# Working on ArteryDB

Read `docs/architecture.md` first: it says what each package owns and how they meet. `docs/format.md`
is the on-disk format, `docs/abi.md` the C ABI. The README is the product goal.

## Commands

```sh
tools/install-blood.sh                 # the pinned Blood compiler, into ~/.blood
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch                        # dependencies, once per checkout
blood test pkg/graph/                  # one package, while you work
python3 -m pytest smoke/               # real use cases on LanceDB and ArteryDB, 30 seconds
tools/check.sh                         # every check, before you push and merge: there is no CI
python3 tools/soak.py --dir /tmp/soak  # an hour or more of mixed work, looking for leaks and decay
python3 tools/platform_check.py        # the same on a Mac or Windows, with a report to send back
```

`blood check` and `blood lint pkg/` are fast. Fix lint warnings; `unused_needs` advice on a function that
still fails `Unsupported` goes away when you build it.

## Rules

- Stay in your package. If you need another package's public signature changed, or `artery.core` or
  `artery.format`, make that a small pull request of its own so other work can pick it up.
- A function that fails `Unsupported` is a contract waiting for a body. Replace the body, drop the
  `_` from its parameters, keep the signature and doc comment true.
- Fail with `artery.core.Error`. Never trap on bytes read from disk or arguments from a caller.
- Only `artery.storage` does I/O, through `std.sys.Fs`, and every durable operation has a power-loss
  sweep like the ones in `pkg/storage/storage_tests.blood`.
- Status codes, section kinds, encoding tags and metric tags are permanent. Add, never renumber.
- The format is frozen: every later build opens today's tables. Changing a stored byte, or what it means,
  follows "Changing the format" in `docs/format.md`. Never edit or delete a table in `pkg/engine/samples`.
- Tuned kernels are tested against `artery.kernel.scalar`, and graph search against
  `artery.core.flat_search`.
- `package.lock` is generated: after changing a dependency run `blood pkg lock`.

## Writing Blood

Blood is new and pre-alpha, so check rather than guess: `blood guide list`, `blood guide traps`,
`blood map --sig 'std.sys.Fs*'`, `blood show --docs NAME`. Things that have already cost time here:

- Implementing `std.Ord` also needs `fn unordered(_a: Self) -> bool { false }`.
- There is no panic. For an impossible case write `assert false` and return some value.
- There is no cast from `[u8]` to `[f32]` or `[u32]`. Mapped data stays bytes: use
  `std.simd.f32x8.load(bytes, at)` and `std.bytes.load_u32_le(bytes, at)`.
- `from { .. }` goes on a trait's method, not on the impl's.
- `defer close(move x)?` keeps a linear value released when a later `?` fails.
- `@target_feature` is refused outside `std`, so one build cannot switch to AVX-512 at run time.
  `BLOOD_CPU=x86-64-v4` or `BLOOD_CPU=icelake-server` (adds VNNI) compiles a whole library for it.
- `f16` conversions do not link on WebAssembly: use `artery.kernel.f16_at` and `narrow_f16`. `fma` is an
  emulated call there, so write `a * b + c`.
- The browser package has to stay under 150 KB: `npm run build` in `bindings/wasm` prints its size. One
  `f32` or `f64` printed in a message adds 16 KB of tables, so say what is wrong with it instead, and
  the first use of std's `sort` or `sort_by` adds 5 KB: `artery.core.sort` does not.
- That package keeps text search and rarely used code in files of their own: `DOORS` in
  `bindings/wasm/scripts/split.mjs` names the functions that begin each. Call `artery.core.need_text()?`,
  `need_extras()?` or `need_regex()?` before anything that reaches one, while the call has changed nothing yet, and
  add the call to `bindings/wasm/test/extras.test.ts`.
- `blood build` is what finds link errors like that one. `blood check` and native tests do not.
