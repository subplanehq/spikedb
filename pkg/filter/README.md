# artery.filter

`artery.filter` parses SQL-style `where` and value expressions into typed forms, evaluates them to document bitmaps or computed columns, and builds and reads column and list indexes. It is pure and performs no I/O, depending only on `artery.core.Columns` and borrowed index section bytes passed in by callers.

## Entry points

- `package.blood` — package manifest: pure package, depends on `artery.core`, `artery.text`, `bitmap`, and `regex`.
- `filter.blood` — core public AST: `Compare`, `Literal`, and `Expr` with SQL null and NaN semantics.
- `parse.blood` — tokenizer and parser for `where` expressions (`parse`) and value expressions (`parse_value`), resolving names and checking types.
- `eval.blood` — evaluates `Expr` to `DocBits` by full scan (`eval`) or with indexes (`eval_indexed`), including range and `LIKE` narrowing.
- `index.blood` — scalar `ColumnIndex` format: `build_index`, borrowed `Index.open`, bin/cut lookup, and range checks.
- `labels.blood` — `ListIndex` for list columns: `build_list_index`, `Index.open_list`, and `array_has*` label lookup.
- `check.blood` — number and text range checks, `LIKE` pattern compilation and matching, and binary-search helpers shared by evaluation and indexes.
- `value.blood` — typed `Value` expression IR: `Value.field`, `Value.eval`, `Value.cast`, column use and renumbering, casts, and widening.
- `run.blood` — column-at-a-time `Block` runtime that executes `Value` operations over many rows.
- `numbers.blood`, `texts.blood`, `times.blood`, `lists.blood`, `rare.blood` — scalar SQL functions for numbers, text, dates/times, lists, and less common operations.
- `patterns.blood` — cached `LIKE` and regular-expression matcher preparation for row-wise matching.
- `extra_types.blood` — `UInt64`, `Decimal128/256`, binary/fixed-size binary, hex literals, and `Map` `element_at` support.
- `roaring.blood` — portable roaring bitmap writer used to serialize index postings.

## Tests

```sh
blood test pkg/filter/
```

Tests live in `filter_tests.blood` and `roaring_tests.blood`; benchmarks are in `filter_bench.blood`.

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
