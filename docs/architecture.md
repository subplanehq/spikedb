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
| `artery.text` | Tokenizer, BM25 index, block-max search | none |
| `artery.filter` | SQL expressions: parser, evaluator, column indexes | none |
| `artery.fusion` | RRF and weighted fusion | none |
| `artery.storage` | Log, manifest, segment files, mapping, locks, recovery, branches, S3 object store and cache | `std.sys.Fs`; native S3 over `http.Client` |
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

`artery.vector.encode_codes` makes a second, much smaller copy of a column: at 768 dimensions 128 bytes
a row, two cache lines, where `I8` has 12 and `F32` 48. A code has a bit for each element, and four bits
for each of the 32 directions in which the rows vary most, which hold over a third of all variance and
would otherwise blur the bits. `Codes.query` gives a `Scorer` over it by the
column's own metric, and `Codes.query_row` one for a stored row. Its distances are estimates: use them
to find candidates, then score those with `Vectors.query`. `codes_help` says which columns gain.

`artery.graph.build` links every row twice, quickly and then with care in the finished graph, and gives rows that few
others link to more links from the free cells of others. `artery.vector.Rounding` decides how a segment
rounds new `I8` rows. The browser package does both too.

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

`Table.add` validates the batch, logs it, then keeps it in memory, where searches scan it. What the
scans need is only ever extended, so a search after a small write pays for that write alone. Vectors
get codes of one byte an element with a bound on their error, which rule out most rows without
changing the answer (`scan.blood`). Text gets small BM25 indexes over runs of rows, merged as they
grow (`logged.blood`).

The first few vector searches after opening walk the graph twice (`cold.blood`). The first walk
(`artery.graph.Explorer`) knows which rows and links it needs next and asks the disk for them
together (`Mapped.read_ahead`), where the search proper would wait for one page after another.

`Table.update` and `Table.merge` (`change.blood`) delete the rows they change and log them again with
their new values, as one operation, or as one new log if they are too many for that. Merging hashes the
keys of the new rows and looks up every row of the table in them, or, for a few keys, only those that the
column's index names.

Once at least half of the logged rows, and 1,024 of them, have been deleted again, a delete or change writes
a new log with only the others (`Table.tidy`), so that a table nobody optimizes stays in proportion to
the rows it holds.

`Table.optimize` turns the logged rows into one immutable segment with its indexes and publishes it,
which atomically replaces the manifest and trims the log. It folds in segments up to twice the size
of what it has gathered so far, so sizes grow geometrically and there are only ever a few, and any
segment that is a fifth deleted. Deletes are a bitmap per segment; row ids change when a segment is
rewritten.

A segment holds every column, a value index for each scalar column, an index of the items for
most list columns, a text index for each string column, and for each vector column its rows plus, from 1,024 rows up, a graph. A vector column's
encoding and metric come from the newest segment's vector header, which is how `Table.create_index`
changes them: it rewrites the whole table. The header also names the filter column, if the user chose
one. `artery.graph.build_grouped` then adds links between rows with equal values in it, and a search
whose filter keeps one value of it follows those (`fixed_fields`, `Graph.in_one_group`).

Changing columns (`pkg/engine/columns.blood`) writes no segment again. The manifest says for each column of
the table which file and field of a segment has it, so a renamed, dropped or copied column costs a
manifest, and a computed one a further file for each segment (`Mapped.part`). The logged rows move to a new
log in the new layout. All of it is published in one step (`artery.storage.Table.change_columns`), under the
write lock. `optimize` rewrites a segment once a fifth of its bytes belong to dropped columns.

Old versions of a table are what publishing leaves behind (`pkg/storage/versions.blood`). Each operation in the
log makes a version, and so does each publish that changes something, so a version is a manifest and a
number of operations from its log. The new manifest lists the ones before it with their files, which `sweep`
then leaves alone. `Table.open_version` opens one read-only, with the same code as the newest, and
`Table.restore` publishes its manifest again, with its rows from the log in a new log.
`Table.forget` publishes a manifest that lists fewer and then removes files: it writes before it frees, but only a
few KB. Someone who has an old version open keeps its files through their mappings. In a browser nothing is kept
(`Options.keep_old`).

Branches (`pkg/storage/branches.blood`, `pkg/engine/branches.blood`) are copy-on-write forks of a table.
Each branch has a `BRANCH-<name>` head beside `CURRENT` and shares the immutable segments of main and
other branches. `COUNTERS` gives manifests, logs and segments one number space across every branch;
branch manifests and logs begin with the parent's operations at the fork version, so version history,
tags, checkout and restore work on a branch as on main. A branch handle is an ordinary engine `Table`
whose store is scoped to that branch; `Table.create_branch`, `Table.diff_branch` and
`Table.cherry_pick_branch` compare rows and schema with main and apply a branch's delta in one publish.
Sweeping keeps every file named by main, any branch, any kept old version or any tag, and refuses to
delete a branch still named as another branch's parent.

How a string column's text is split into words is part of the schema (`Field.text`), since a query has to
be split the same way. `Table.create_text_index` changes it: it writes every segment again with new text
indexes, copies the other sections as they are, and publishes both with one manifest. Stemmers for languages
other than English are small programs in `pkg/text/languages.blood`, which `tools/snowball.py` makes from
Snowball's own and `pkg/text/snowball.blood` runs. They take 80 KB, so the browser module leaves them out.
Words by dictionaries (`WordRule.Icu`, `pkg/text/icu.blood`) need 4 MB of data, which `tools/icu_words.py` makes from
ICU4X's. The engine maps that file when a table first needs it (`Table.need_data`), from the directory
`Database.with_data` was given; the C library gives its own.

A query unlike anything stored, such as a caption searched against pictures, misleads the vector codes
and is about equally far from every row. `artery.graph` sees both in what a search found, and only then
searches again: with exact distances (`rescore`), or keeping 256 candidates (`is_crowded`).

What earlier versions stored differently is found when a table opens and handled in `upgrade.blood`, which
the next `optimize` makes unnecessary by rewriting those segments.

An expression parses to a typed `Value`, which works out whole columns for a list of rows
(`Value.eval`). `where` first lowers it to an `Expr`, whose comparisons with constants an index or a fast scan
can answer; only what is left over runs as a `Value`, on the rows those kept. `select.blood` in the engine runs
the `compute` columns of a query on the rows found.

`Table.search` runs the filter to a `DocBits` for each segment and removes deleted rows. In a segment
`artery.filter.eval_indexed` reads the `ColumnIndex` and `ListIndex` sections that `build_index` and
`build_list_index` made at `optimize`;
rows not yet in one are scanned with `eval`. It then searches the graph, which scans instead when few
rows are left, runs BM25 with table-wide statistics, scans rows not yet in a segment, and merges by
`RowId`. Where a segment has vector codes, the graph is walked by those and only the finalists are
scored from their rows. `artery.graph.build_coarse` builds with codes in the same way, even for columns
whose codes are too large to store. A query for another metric than the graph was built for is answered by scanning. A hybrid
query takes the best `max(limit, ef)` of each side into fusion. From 32,000 rows on, the two sides
are searched on two threads.

## Several at once

`Table`s of one directory, in one process or many, share it through its files (`Options.shared`).
`Table.refresh` looks whether `CURRENT` is another file or the log has grown, applies new operations,
and starts over after a publish. A write takes the lock, refreshes, appends and lets go
(`Table.begin`, `Table.end`), and repairs what a writer that died left behind.

`optimize` builds its segment without the lock and takes it to publish. Operations logged meanwhile
stay in the log, where deletes of rows that moved get their new ids (`publish_moved`). If someone else
published first the work is thrown away and done again, the third time under the lock. So that deletes
and updates do not cause that, `Table.tidy` waits for a later write while someone builds, which shows by
a shared file lock on the log (`Table.begin_build`). Naming a version and removing old ones publish too,
but leave log and segments as they are, which `refresh` notices (`Table.take_over`): what was built still
fits. `restore` and changes of the columns do cost a build.

A segment is written and flushed before the lock is taken (`Table.save_ahead`), so that writers only wait
while it is renamed and the log copied.

Tables run `optimize` by themselves. After each write `is_worn` in `pool.blood` looks whether enough rows
wait for it. If so, `shim.c` starts a thread that takes the place of a build, with `Tasks.width` at 1 until
a call waits for that place. The build writes nothing, and what does, `Table.publish`, has a gate of its
own (`Lane.Publish`), so closing a handle never waits for a build and nothing is written afterwards. A thread
that is stopped by a bug stays noted as running, so the same bug is not hit again and again.

An `s3://` database (`pkg/storage/object_store.blood`, `s3.blood`) keeps the same files as objects under
`<prefix>/<name>.artery/`. Immutable segments, manifests and logs are uploaded once; the head (`CURRENT`
or `BRANCH-<name>`) is replaced with an `If-Match` conditional PUT on its ETag, retried with jitter on
`412`, and a conditional `LOCK` object serialises writers. `COUNTERS` is reserved with a conditional
PUT. The client is pure Blood: SigV4 signing, XML parsing, bounded retries and multipart uploads.
Immutable files are mirrored into a local cache and read through the same `mmap` path as local tables;
the cache is keyed by endpoint, bucket, prefix and table so processes can share it. All of S3 is left
out on WebAssembly.

An engine `Table` does one thing at a time, so behind each handle `artery.capi` keeps a few
(`pool.blood`): one a core for searches, one for writes and one for builds. Each holds its own copy of
the logged rows, so a large log takes that much more memory while many search it. WebAssembly and
Windows have one table a handle and do not share (`CAN_SHARE`): a publish replaces and removes files,
which Windows refuses while anyone has them open.

## Crashes and damage

A write is safe once the call returns: `add` and `delete` flush the log, and creating or replacing a
table, `optimize` and `create_index` build everything beside what is there and then replace `CURRENT`.
A replaced table keeps its directory and goes on counting manifests, logs, segments and operations from
the old one, so those who have it open find another published state, whose schema may differ. `artery.storage`
tests this on a simulated disk and as a model (`protocol_tests.blood`), including branch create, writes,
delete and garbage collection. `tests/safety` tests it from outside: it runs sessions through the Python
and Node packages with `disk.c` preloaded, which kills the process or fails the call at any change to a
file, and writes the changes down so that `disk.py` can make the files a power loss might leave.

A call that finds the disk full changes nothing. Deletes are logged, except those of 1,024 rows or more
that leave a segment empty or free more of the log than is left: `Table.tidy` publishes these, which
takes less space than logging every row id. The space of the rows comes back when `Table.forget` removes the
versions that have them, in a browser at once.

The log, manifest and segment headers are checked on opening. The sections of a segment are not, because
that means reading all of it: `optimize` and `create_index` check those that hold rows before they copy
them, and `Table.verify` checks everything, spreading sections over the cores where there are several.
`Options.verify_on_open` (and `Database.set_verify_on_open` / `artery_set_verify_on_open`) makes opening
check every section too, failing `Corrupt` immediately; it is off by default. Until one of them runs, a
search can return damaged rows.

## The C library

Large scans, index builds and `optimize` use every core through `std.tasks`. The exports provide the
pool of threads, which `BLOOD_THREADS` limits; WebAssembly runs the same code on one.

`artery.capi` keeps open databases, tables and results in `std.hot`, whose handles are checked, so a
stale or mistyped one is an error rather than a crash. Every call that uses files goes through `run`,
and its export chooses the file system. `shim.c` holds the last error of each thread.

Python reads one result at a time, so with several threads most of the time once went into waking them up.
`shim.c` therefore lets no more threads search than there are cores, each for a few milliseconds before the
next (`artery_shim_enter`), and lets a search return only when its thread may read the result at once
(`artery_shim_take_turn`). Both only save time: a thread that waits long goes ahead anyway.

## Platforms

The builds need AVX2 on x86-64, ARMv8.2 with dot product on Linux arm64 (Graviton 2 or a Raspberry Pi 5,
not a Pi 4), and macOS 15 on Apple silicon. On an older processor `artery_connect` fails `Unsupported`:
`shim.c` looks before any other code can use a missing instruction. `BLOOD_CPU=generic` builds for all of
them, slower. A Linux build needs a glibc as new as the one it was linked with. Windows is experimental,
as Blood is there.

`python3 tools/platform_check.py` tests everything on the computer it runs on, and prints what to report.
A table is the same bytes everywhere, so a database can be copied between platforms and browsers. That is
why `create_table` refuses names such as `aux`, which Windows keeps for devices.

## The WebAssembly module

It has to be small to download, so it is compiled another way than the native library.
`tools/wasm-cc` stands between Blood and clang: everything is built for size and linked as one unit,
apart from the functions its `HOT` pattern names, which are built for speed. Add a function there when
a browser profile shows it. Then `bindings/wasm/scripts/build.mjs` runs Binaryen and prints the size.

Two things make the most difference. Generic code is compiled for every type it is used with, so on
WebAssembly the engine uses the types in `pkg/engine/single.blood`, which stand for all the others. And
Blood writes out common steps, such as appending to a string, wherever they are taken, so `tools/wasm-cc`
turns the largest of them into calls. It finds them by the text Blood 0.0.22 writes: after changing the
compiler version, compare the size.

Every call that can fail gets a place for its result and a way out of its own. `tools/wasm_results.py`
makes them share, and lets a callee write its error straight to where the caller's goes. It works on
the program's text, so its test runs random programs before and after.

Some code is smaller there than in the native library, and gives the same results:

- `tools/wasm-small.c` replaces standard functions that are long because they are fast, such as XXH64 and
  UTF-8 validation. `tools/wasm-small.test.mjs` tests it.
- Combined text searches (`pkg/engine/words.blood`) find every row of each part and then put them together. Only a
  plain search, or one phrase, stops at the best rows.
- Text search does without rough scores: see `best_docs` in `pkg/text/search.blood`.
- `artery.storage.reason` and `Table.plan` say less about what went wrong, with the same error kinds.

`bindings/wasm/scripts/order.mjs` puts functions that look alike next to each other, which gzip then
finds.

Text search, what most pages never use and regular expressions are in files of their own. `bindings/wasm/scripts/split.mjs`
names the functions that begin each and moves there whatever only they reach; in the core each is a jump
through a place in the function table that its file fills in. `data.mjs` does the same for constants, from
the linker's notes on which function uses which. Before anything that reaches one of those functions, and
before the call has changed anything, the engine calls `artery.core.need_text`, `need_extras` or `need_regex`, which fails
when the file is not there yet. `src/engine.ts` then fetches it and makes the same call again. The files share
addresses, so the name under which they ask for the core's memory is a hash of the build.

S3, HTTP/TLS/XML and branches are native-only, and the browser keeps only the newest version; the
corresponding code and history functions are compiled out (`CAN_REMOTE`, `CAN_BRANCH`, `can_keep`).
