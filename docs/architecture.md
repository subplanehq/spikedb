# Architecture

```text
 bindings/python   bindings/node   bindings/wasm
          \             |             /
                  artery.capi               C ABI, Arrow IPC in and out
                       |
                 artery.engine              databases, tables, query planning
        /        |       |       |        \
   storage    vector   graph    text    filter, fusion
        \        |       |       /
             format    kernel
                  \     /
                artery.core                 shared types and traits (kernel does not need it)
```

| Package | Owns | I/O |
|---|---|---|
| `artery.core` | `Error`, `Metric`, `Encoding`, `RowId`, `Schema`, `Batch`, `Query`, `TopK`, `DocBits`, and the traits below | none |
| `artery.format` | Segment container, vector row layout, log frames | none |
| `artery.kernel` | Distance loops over raw bytes; `scalar` is the reference | none |
| `artery.vector` | Quantization, and scoring a query against stored rows | none |
| `artery.graph` | HNSW / Vamana build and search | none |
| `artery.text` | Tokenizer, BM25 index, Block-Max WAND | none |
| `artery.filter` | `where` parser and evaluator | none |
| `artery.fusion` | RRF and weighted fusion | none |
| `artery.storage` | Log, manifest, segment files, mapping, locks, recovery | `std.sys.Fs` |
| `artery.webfs` | `std.sys.Fs` for WebAssembly, answered by JavaScript | JavaScript imports |
| `artery.engine` | Joins all of the above | through storage |
| `artery.capi` | Exported C functions | through engine |

## Where the parts meet

Four traits in `artery.core` keep the packages apart, and each has a simple implementation to build
against today:

| Trait | Implemented by | Used by | Works now |
|---|---|---|---|
| `Scorer`: query to document distance | `artery.vector` | `artery.graph`, `flat_search` | yes |
| `Points`: document to document distance | `artery.vector` | `artery.graph.build` | yes |
| `DocSet`: which documents may be returned | `DocBits`, `AllDocs` | `artery.graph`, `artery.text` | yes |
| `Columns`: typed values by field and document | `Batch`, `artery.storage` | `artery.filter`, `artery.text` | `Batch` |

Score lists of documents through `Scorer.dist_many`: rows in a large segment are cache misses, and it
overlaps them, which roughly halves the time per row.

Indexes see `u32` document numbers inside one segment. Only the engine and fusion see `RowId`.

## Conventions

- A distance is better when smaller; a score is better when larger. `Near` and `Match` keep them
  apart. L2 is squared, cosine is `1 - cos`, dot is `1 - dot`.
- Ties go to the lower document number and NaN sorts last, so results are repeatable.
- An index is built into bytes and opened from borrowed bytes. Opening copies nothing, so the same
  code serves a mapped file and a buffer in a browser.
- `@derive(std.SoA)` makes columns out of owned `Vec`s. Use it for data being built in memory. It
  cannot lie over a mapped file, so stored columns are the byte layouts in `docs/format.md`.

## A write, and a search

`Table.add` validates the batch, logs it, then keeps it in memory. `Table.optimize` turns logged rows
into one immutable segment with its indexes and publishes it, which atomically replaces the manifest
and trims the log. Deletes are a bitmap per segment.

`Table.search` runs the filter to a `DocBits` for each segment and removes deleted rows. In a segment
`artery.filter.eval_indexed` reads the `ColumnIndex` sections that `build_index` made at `optimize`; rows
not yet in one are scanned with `eval`. It then
searches the graph, which scans instead when few rows are left, runs BM25 with table-wide statistics, scans rows
not yet in a segment, and merges by `RowId`.
