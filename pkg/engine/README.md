# artery.engine

`artery.engine` owns databases, tables, immutable segments, logged writes, column changes, branches,
versions, and query planning and execution, joining every other ArteryDB package. It reaches disk only
through `artery.storage`; the tables in `samples/` are immutable compatibility fixtures that every
future version must keep opening, so never edit or delete them.

## Entry points

- `package.blood` — package manifest: dependencies and capabilities.
- `engine.blood` — `Database`, `connect`/`open_with`, table lifecycle, and reserved result columns.
- `search.blood`, `words.blood` — `Table.search`, vector/text/hybrid planning, BM25F, and ordering.
- `rows.blood`, `segment.blood`, `logged.blood`, `scan.blood` — row storage, segments, logs, and scans.
- `change.blood`, `columns.blood`, `select.blood` — `update`/`merge`, schema evolution, result columns.
- `branches.blood`, `versions.blood`, `cold.blood`, `single.blood`, `upgrade.blood` — history, reads,
  WebAssembly single-type builds, and older segment formats.
- `samples/` — saved fixture tables opened by `sample_tests.blood`; never edit or delete.

## Tests

- `engine_tests.blood` and the other `*_tests.blood` files cover tables, writes, columns, branches,
  versions, indexes, searches, and upgrades; `sample_tests.blood` opens every fixture in `samples/`.

```sh
blood test pkg/engine/
```

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
