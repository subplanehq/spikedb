# artery.core

Shared types, traits, and pure helpers used by every other ArteryDB package: errors, schemas,
vector metadata, cell layouts, document bitmaps, ranking, and query definitions. This package does
no I/O and has no dependencies (`caps: []`); kernels, indexes, storage, and bindings build on it.

## Entry points

- `package.blood` — declares `artery.core` and its zero-capability boundary.
- `error.blood` — the shared `Error` enum and stable numeric C ABI codes.
- `types.blood` — `Metric`, `Encoding`, vector validation/tags, and `RowId`.
- `schema.blood` — column schemas, `ColumnType`, `Meaning`, text rules, and expressions.
- `language.blood` — supported text languages and their permanent tags/names.
- `cells.blood` — stored cell byte layout and bounds-checked `CellReader`.
- `docs.blood` — `DocSet`, `AllDocs`, `AnyDocs`, and the `DocBits` bitmap.
- `score.blood` — `Scorer` and `Points` traits plus reference `flat_search`.
- `rank.blood` — `Near`/`Match`/`Scored` ordering and the `TopK` heap.
- `query.blood` — `Query`, `Fusion`, `Words`, `Fuzzy`, and `OrderTerm` types.
- `extras.blood` — WebAssembly split-file guards (`need_text`, `need_extras`, `need_regex`).
- `small.blood` — compact fallbacks for sorting, number parsing, and byte search.

## Tests

- `core_tests.blood` covers ranking, `DocBits`, schemas, cells, and score/search contracts.
- `small_tests.blood` checks fallbacks against the standard library with seeded cases.
- Run with `blood test pkg/core/`.

## Gates

- `just check` — full `blood check`, lint, tests, and builds.

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
