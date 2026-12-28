# ArteryDB Architecture

> This document describes **what** ArteryDB guarantees and **how its packages
> fit together** — never internal implementation details. For exact byte
> layouts, ABI signatures, tuning, and algorithms, read the packages and tests
> directly; code and tests are the source of truth.

## 1. End goals

1. **Sub-millisecond embedded retrieval.** Dense vectors, BM25 text, and
   metadata filters run in one in-process pass, directly inside the caller's
   application.
2. **Zero-bloat, local-first.** No server, no daemon, no network hop required;
   local disk is the default and object storage is an option.
3. **Drop-in LanceDB migration.** Python, Node, and browser bindings mirror the
   LanceDB surface so existing workloads move by changing an import line.
4. **Deterministic, exact answers.** Distances, scores, tie-breaking, and
   platform-independent data bytes give the same results everywhere.
5. **Durable, recoverable state.** A completed write is safe on disk; crashes
   and full disks leave a consistent table, and old versions and branches are
   first-class.
6. **One engine, many hosts.** The same core serves native processes and
   browsers through WebAssembly, with pure Blood I/O adapters at the edges.

## 2. Non-goals

- **No server required.** ArteryDB is a library, not a service to operate.
- **No distributed consensus or cluster.** One table is shared by processes
  through files and locks, not by a replicated cluster.
- **No lakehouse bloat.** ArteryDB stays a retrieval engine, not a multimodal
  data lake for large-scale ML pipelines.
- **No runtime model inference in the core.** Callers supply vectors and text;
  ArteryDB indexes, filters, and searches them.
- **No general-purpose OLTP.** There are no multi-statement transactions or row
  locks; each call commits atomically.

## 3. Package map & dependency boundaries

Dependencies flow downward. Higher layers depend on lower ones; pure packages
do no I/O.

```text
 bindings/python     bindings/node     bindings/wasm
         \                  |                 /
          +-----------------+----------------+
                            v
                      artery.capi             C ABI, Arrow IPC in and out
                            |
                            v
                     artery.engine            databases, tables, query planning
        +---------+---------+---------+---------+---------+
        v         v         v         v         v         v
      storage   vector    graph     text     filter    fusion
        \         \         |         /         /         /
         +--------+---------+---------+---------+---------+
                            v
                    format          kernel
                       \              /
                        v            v
                        artery.core           shared types and traits

     artery.webfs (WebAssembly only) supplies std.sys.Fs through JS imports.
```

| Package | Owns | Boundary rule |
|---|---|---|
| [artery.core](pkg/core/README.md) | `Error`, `Metric`, `Encoding`, `RowId`, `Schema`, `Batch`, `Query`, `TopK`, `DocBits`, and the shared traits | Depends on no other ArteryDB package; zero I/O; changes here are small standalone PRs |
| [artery.format](pkg/format/README.md) | Segment container, vector row layout, log frames | Pure bytes, no I/O; every stored-byte change follows `docs/format.md` and never edits saved samples |
| [artery.kernel](pkg/kernel/README.md) | Distance loops over raw bytes; `scalar` is the reference | Pure math, no I/O; tuned kernels are tested against scalar; no runtime feature dispatch |
| [artery.vector](pkg/vector/README.md) | Quantization, codes, rounding, and scoring a query against stored rows | Pure; implements `Scorer` and `Points`; approximate codes only nominate candidates for exact scoring |
| [artery.graph](pkg/graph/README.md) | HNSW / Vamana build and search, beam traversal | Pure; works on segment-local `u32` document numbers through `Scorer`, `Points`, and `DocSet` |
| [artery.text](pkg/text/README.md) | Tokenizer, text rules, BM25 index, block-max search | Pure; splitting rules are schema-owned; indexes string columns only |
| [artery.filter](pkg/filter/README.md) | SQL expressions: parser, typed evaluation, column and list indexes | Pure; lowers filters to `DocBits` over segment-local rows; never sees `RowId` |
| [artery.fusion](pkg/fusion/README.md) | RRF and weighted fusion of ranked lists | Pure; combines score lists produced by the engine |
| [artery.storage](pkg/storage/README.md) | Log, manifest, segment files, mappings, locks, recovery, versions, branches, S3 object store and cache | The only package that does I/O, through `std.sys.Fs`; every durable operation has a power-loss sweep |
| [artery.webfs](pkg/webfs/README.md) | `std.sys.Fs` for WebAssembly, answered by JavaScript | Browser-only I/O adapter; no storage policy of its own |
| [artery.engine](pkg/engine/README.md) | Joins the packages above: tables, segments, rows, writes, search, optimization, branches | All disk access goes through `artery.storage`; only the engine and fusion see `RowId` |
| [artery.capi](pkg/capi/README.md) | Exported C functions, Arrow IPC in and out, handles, thread pool, error reporting | Thin boundary over `artery.engine`; no storage or query logic of its own |

## 4. Core traits & conventions

Four traits in `artery.core` keep packages independent and give each seam a
simple implementation to build against:

| Trait | Implemented by | Used by | Purpose |
|---|---|---|---|
| `Scorer` | `artery.vector` | `artery.graph`, flat search | Query-to-document distance, including batched `dist_many` |
| `Points` | `artery.vector` | `artery.graph.build` | Document-to-document distance |
| `DocSet` | `DocBits`, `AllDocs` | `artery.graph`, `artery.text` | Which documents may be returned |
| `Columns` | `Batch`, `artery.storage` | `artery.filter`, `artery.text` | Typed values by field and document |

Conventions:

- **Distances and scores.** A distance is better when smaller; a score is
  better when larger. `Near` and `Match` keep them apart. L2 is squared,
  cosine is `1 - cos`, and dot is `1 - dot`.
- **Tie-breaking.** Ties go to the lower document number and NaN sorts last, so
  results are repeatable.
- **Zero-copy open.** Indexes are built into bytes and opened from borrowed
  bytes. Opening copies nothing, so the same code serves a mapped file and a
  buffer in a browser.
- **Column ownership.** `@derive(std.SoA)` builds columns from owned `Vec`s for
  data in memory; stored columns are the mapped byte layouts in
  `docs/format.md`, never a live struct overlay.
- **Row identity.** Indexes see `u32` document numbers inside one segment. Only
  the engine and fusion use table-wide `RowId`.
- **Errors are values.** Failures are `artery.core.Error`; the core never traps
  on bytes read from disk or arguments from callers.

## 5. How the pieces work together

### Write & optimize path

`Table.add` validates a batch, logs it, and keeps it in memory where searches
scan it. Vectors get coarse one-byte-per-element codes with error bounds that
rule out most rows; text gets small BM25 indexes over runs of rows, merged as
they grow. Updates and merges delete changed rows and log them again as one
operation. `Table.tidy` rewrites the log when enough of it is deleted rows.

`Table.optimize` turns logged rows into one immutable segment with its indexes
and publishes it by atomically replacing the manifest and trimming the log.
Segments fold together geometrically, so only a few exist; deletes are
per-segment bitmaps. A segment holds every column, value and list indexes,
text indexes, and vector rows plus a graph once large enough. Schema-level
changes such as re-indexing vectors or text, or changing columns, publish a new
manifest that maps columns to segment files, rewriting only what changes.
Tables also optimize themselves in the background after enough pending rows.

### Read & hybrid search path

`Table.search` first turns the filter into a `DocBits` per segment and removes
deleted rows. Indexed filters use the stored column and list indexes, scanning
rows not yet covered; vector search walks the graph using coarse codes to find
candidates and scores finalists from their exact rows, falling back to scans
for small result sets or mismatched metrics. When few rows pass a filter, a
stored region number for each row lets the scan begin with the rows likely to be
near and stop once going on brings little. Text search runs BM25 with
table-wide statistics, and rows not yet in a segment are scanned. Candidates
are merged by `RowId`.

A hybrid query takes the best `max(limit, ef)` from each side into fusion.
Large scans and cold graph walks use read-ahead and all cores where available.

### Versions & copy-on-write branches

Every operation in the log and every publish that changes something leaves a
version: a manifest plus a range of log operations. The newest manifest lists
prior versions and their files, which sweeping preserves. `Table.open_version`
opens one read-only with the same code as the newest; `Table.restore`
publishes its manifest again; `Table.forget` drops references and then removes
files after the new state is durable. Open mappings keep old files alive.

Branches are copy-on-write forks with their own `BRANCH-<name>` head. They
share immutable segments with main and each other. A global `COUNTERS` file
gives manifests, logs, and segments one number space, while branch manifests
and logs begin with the parent's operations at the fork point, so versions,
tags, checkout, restore, diff, and cherry-pick work on branches as on main. A
branch handle is an ordinary engine table scoped to that branch. Sweeping keeps
everything named by main, any branch, any kept version, or any tag.

### Object store & browser Wasm

An `s3://` database stores the same files as objects under
`<prefix>/<name>.artery/`. Immutable segments, manifests, and logs are uploaded
once. The head is replaced with an `If-Match` conditional PUT on its ETag,
retried with jitter on conflicts, and a conditional lock object serializes
writers. The pure Blood S3 client handles signing, XML, bounded retries, and
multipart uploads. Immutable files are mirrored into a local cache keyed by
endpoint, bucket, prefix, and table, then read through the same `mmap` path as
local tables. S3 is excluded from WebAssembly builds.

The browser module is built for download size: it runs the same engine code on
one thread, compiles one concrete set of engine types, and splits rarely used
text, extras, and regex code into lazily fetched chunks guarded by
`need_text`, `need_extras`, and `need_regex`. S3, HTTP/TLS/XML, branches, and
old versions except the newest are compiled out. In a browser, handles do not
share a table, and only the newest version and current branch head are kept.

## 6. Further reading

- [docs/format.md](docs/format.md): On-disk format, versions, and format-change rules.
- [docs/abi.md](docs/abi.md): C ABI contract, handles, threading, and errors.
- [docs/laws.md](docs/laws.md): Whole-system engineering laws and checks.
- [CODE_RULES.md](CODE_RULES.md): Implementation design laws for Blood code.
- [AGENTS.md](AGENTS.md): Contributor and agent workflow rules.
