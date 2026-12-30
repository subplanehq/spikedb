# On-disk format

Frozen since 25 December 2026: every later version of SpikeDB opens the tables written from then on, with
all their rows and with right answers. The [older ones](#versions) still open too. The format can grow, but
only as [Changing the format](#changing-the-format) says. A table that a later version wrote may need that
version: an older one then refuses it, and never misreads it. This holds for tables in a
directory, as described here. A way to keep tables in object storage would be frozen on its own.

All integers and floats are little-endian. `pkg/format` implements the parts marked *built*; the rest is the
plan for the package named.

## Versions

Each file and each index that has changed carries its own version, and a build reads every version up
to its own. A higher one fails `Version` (status 7) before anything else in the file is looked at.

| What | Version | Written since | Change |
|---|---|---|---|
| Manifest, log | 1 | the start | |
| | 1 | PR 59 | notes after a log's end and in `wal-<n>.end`; older builds cut off the first and skip the second |
| Manifest | 2 | PR 74: bytes, lists, structs, dates | type 5, and fields with details; still 1 for a table that has neither |
| | 2 | vectors of bytes | encoding 4 and metric 3, which builds of PR 74 take for damage |
| | 3 | PR 78: text rules | the third number of a `Str` field, 0 before, says how its text is split; still 1 or 2 when that is 0 in all |
| | 4 | PR 85: languages, runs of characters, code, icu | more bits of that number, and the fourth one; still 3 or less for a table without these |
| | 5 | changed columns | after each segment, further files and where each column is; still 4 or less when every segment holds its columns itself |
| | 6 | phrases, own stop words, "won" no longer an English stop word | bits 13 and 15 of that number, and the fifth one of a `Str` field; the lists of version 5 are always there; still 5 or less for a table without these |
| | 7 | versions | the history after the segments; every manifest is written as this version from now on |
| | 8 | native `UInt64` and `Map` | detail 1 with 64 bits unsigned, and detail 12 (`Map`); every manifest is written as this version from now on |
| Log | 2 | `update` and `merge_insert` | operation 3, and a time in every operation |
| Segment file | 1 | the start | see below |
| | 2 | PR 56 | none in the layout: it marks files free of what version 1 may hold |
| | 3 | turned vectors | bytes 20 to 24 of a vector header; still 2 for a file without such a column |
| Column value index | 1, 2 | the start, PR 23 | cuts in place of a bitmap for every 64 bins |
| List index | 1 | the start | sections of kind 12, which older builds skip: they read the lists |
| Vector codes | 0 | the start | sections of kind 11 |
| | 1 | turned rows and heads | sections of kind 13, which older builds skip: they walk the graph by the rows |
| Regions | 1 | December 2026 | sections of kind 14, which older builds skip: they score every row that passes a filter |
| Graph | 0, 1 | the start, PR 55 | room for links within groups; 0 also stands for the unpacked layout below |
| Text postings | 0, 1 | the start, PR 39 | four bits for every document for common words |

Several builds wrote segments of version 1, so opening one checks for two things
(`pkg/engine/upgrade.blood`):

- Before PR 16, `norm2` of an `I8` row was the length of the original vector, which makes L2 distances
  wrong. Every length is worked out again from its row, which reads the whole column. If any differs,
  the new ones are used and the graph, built from the wrong ones, is not.
- Before PR 35, a graph's neighbors were not packed. Such a graph is not used.

Without its graph a segment is scanned: slower, with the same answers or better. The next `optimize`
writes such a segment again from its rows, as version 2.

## Changing the format

The format is frozen, so support for reading what an earlier version wrote is never dropped. Rows must never
be lost to an upgrade, and an older build must never misread a newer file. So, for any change to the bytes of
a file or to what they mean, including how words are split:

1. Raise the version of what changed. If builds already released would accept the new bytes and
   misread them, raise that of the segment file, manifest or log too, so that they refuse the file.
   They skip a section of an unknown kind, so one they must not ignore needs this as well.
2. Keep reading every older version of the rows: schema, vectors, side data, columns, validity, log
   and manifest. An older index may instead be left unused and rebuilt from the rows, if searches
   until then give right answers without it. Text indexes have no such fallback, so keep reading them.
3. Never put a new kind of record in a log whose header has the old version. Publish first.
4. Never reuse a tag or a version, and never give zeroed or reserved bytes a meaning without step 1.
5. Save a table written by the new version, and never change or remove a saved one:
   `SPIKE_SAMPLE=$PWD/pkg/engine/samples/<name> blood test pkg/engine/ -k "a new table passes"`.
   Name it by the segment version, and by the commit if that has several. If the change is to
   something the sample table lacks, add that to a new table of its own in `sample_tests.blood`, as
   those with links by tag (`samples/links-*`), of every type (`samples/types-*`, of which `types-2-lists` has a list index), with text rules
   (`samples/texts-*`), with vectors of bytes (`samples/bytes-*`), with changed rows
   (`samples/changes-*`), with other languages and tokenizers (`samples/words-*`), with changed
   columns (`samples/columns-*`), with phrases (`samples/phrases-*`), with `I8` vectors long enough to be turned (`samples/wide-*`) and with old versions (`samples/versions-*`) are.
6. Add a line to the table above.

`blood test pkg/engine/` opens every saved table, compares every row and every kind of query with what
was written, then does so again after `optimize` and after rebuilding all indexes.

## Directory

SpikeDB used to be called ArteryDB. The `.artery` ending, the marks that begin with `ARTERY` and the key
`artery.embedding_function` are stored, so they keep the old name.

```text
<database>/<table>.artery/
  CURRENT             name of the live manifest of main, replaced atomically
  BRANCH-<name>       head of branch <name>, replaced atomically (see below)
  COUNTERS            global next manifest, log and segment numbers, once branches exist
  .CURRENT.mark       there while a head is being replaced
  MANIFEST-<n>        schema, live segments, deleted-row bitmaps, first live log sequence, history
  wal-<n>.log         log frames
  wal-<n>.end         how much of that log there was when it was closed, optional
  seg-<id>.art        segments, immutable, shared by main and every branch
  .seg-<id>.new       a segment that is written before its publish takes the lock
  LOCK                locked with flock by whoever is writing
```

Files are written and flushed before anything names them, so renaming `CURRENT` is the only step that
changes the table. Numbers and segment ids are never used again, and segment `0xffffffff` never
exists: row ids of logged rows use it.

The live manifest lists the older ones that are kept, with their logs and segments. Whoever holds the lock
removes files that it does not name, and a `.seg-<id>.new` unless someone has the live log locked, which
is how a program says that it is building segments. When one was there, or `.CURRENT.mark`, the last writer may have died
between renaming `CURRENT` and flushing the directory, so the directory is flushed before anything is written.
The mark is written, and its name flushed, before `CURRENT` is renamed. What is in it does not matter.

Dropping a table removes `CURRENT`, then every file but `LOCK`, and moves the directory to
`<name>.artery.dropped` before that goes too. One a crash left there can be deleted.

`CURRENT` holds `MANIFEST-<n>` and nothing else.

### Branches and counters

A branch is copy-on-write: its manifest names the same immutable `seg-<id>.art` files as main or its
parent, and only its own manifest and log are new. A branch head is a file `BRANCH-<name>`:

| Bytes | Field |
|---|---|
| 0..8 | `ARTERYB1` |
| 8..12 | version, 1 |
| 12..16 | 1 when forked from another branch, 0 from main |
| 16..24 | parent version |
| 24..32 | manifest number |
| 32..40 | manifest file length |
| 40..44 | branch name length |
| 44..48 | parent branch name length, 0 for main |
| 48.. | branch name, parent branch name, then XXH64 of all earlier bytes |

A branch's manifest is the same format as main's. Its first version is the parent version it was
forked from; its log begins with a copy of the parent's operations up to that version, so opening a
branch version or traversing its history uses the same manifest, log and version rules. A publish on
a branch uses the same manifest and log format and renames its own head file. Main stays on
`CURRENT`, so tables without branches are unchanged.

`COUNTERS` is 48 bytes: `ARTERYCT`, version `u32` (1), zero `u32`, next manifest, next log and next
segment as `u64`, and XXH64 of the first 40 bytes. It appears when the first branch is made, seeded
from the largest files and manifest `next_segment` there are. Every new manifest, log, segment and
further column file then takes its number from it, so two branches never write the same name. Gaps
left by a failed call are never reused.

A build that knows no branches would remove their files while it cleans up. It refuses a manifest of
version 8, so making a branch of a table whose live manifest is older first publishes main as version 8,
with the same rows, version and history. Only then is the branch head written.

`Table.forget` and the sweep after opening or publishing consider every file named by `CURRENT`, by
every live branch head, by every kept old version of main and each branch, and by every tag. A file
still used by any branch is never removed. Deleting a branch writes no manifest: it removes its
`BRANCH-<name>`, flushes the directory, and sweeps the files that only it used. A branch still named
as `parent_branch` by another branch cannot be deleted.

### S3

An `s3://bucket/prefix` database keeps the same directory layout as objects: each table under
`<prefix>/<name>.artery/`, with `CURRENT`, `BRANCH-<name>`, `COUNTERS`, `MANIFEST-*`, `wal-*`,
`seg-*` and, while a writer holds it, a `LOCK` object. Every new manifest, log, segment and column
file has the same bytes as on a local disk. Immutable objects are uploaded once; a head replacement
uses `If-Match` with the previous ETag (or `If-None-Match: *` when creating a table or branch, and
when seeding `COUNTERS`), and `412 Precondition Failed` causes a head refresh and a bounded retry.
`LOCK` holds `<timestamp>-<attempt>-<token>` and is broken when it is older than 300 seconds; unlock
deletes it only if it still holds the same token. Remote manifests, logs, segments and heads are
mirrored into a local cache directory and read through the same mapping path as local files. An open
table remembers the ETag of the head it shows, so a refresh can send `If-None-Match` and accept
`304 Not Modified`.

Objects cannot be appended to, so every add uploads the log again under a new number, with a manifest
that names it. Once the head points at them, the writer deletes the log and manifest they replace,
unless a kept version still needs them. A reader that finds an object gone fetches the head again, and
if that has changed starts over from it.

A table can be dropped and another made under its name while some machine still has the old one's files
or an open handle. So a new table's first manifest and log are not 1 but the microseconds since 1970
when it is made, and `COUNTERS` goes on from there: no manifest, log or head of one table has the name
and bytes of another's, and a write that expects the old head gets `412`. Segment ids do start at 0
again, so a cached segment is used only if its length and checksum are those in the manifest.

Sweeping considers `CURRENT`, every `BRANCH-<name>`, every kept old version and tag, and `COUNTERS`;
`LOCK` and dot files are never swept.


## Manifest (*built*)

| Bytes | Field |
|---|---|
| 0..8 | `ARTERYM\0` |
| 8..12 | version, 1 to 8 |
| 12..16 | zero |
| 16..24 | file length |
| 24..32 | XXH64 of the file without this field |
| 32..40 | `n`, as in the file's name |
| 40..48 | number of the live log |
| 48..56 | last operation the segments include |
| 56..60 | id the next segment gets |
| 60..64 | number of segments |
| 64..72 | length of the schema, which follows |

After the schema, for each segment: id `u32`, documents `u32`, file length `u64`, the checksum in the
segment's header `u64`, and a `u32` that is 1 when a bitmap of deleted rows follows, laid out like
column validity.

From version 5 on, two lists end each segment, for a table whose columns have changed since it was
written. First its further files: their number, and for each the id `u32`, file length `u64` and header
checksum `u64`. They are segment files of the same documents, with only the columns made later. Then
the number of places, 0 or one for each field of the schema: file `u32`, 0 for the segment's own and from
1 on for a further one, and field `u32` in that file. So dropping, renaming or copying a column writes a
manifest and no rows. Two columns may have the same place. A vector column whose file has no rows for it, only a header, is
null in every row.

From version 7 on the table's history comes last:

| Field | |
|---|---|
| `version`, `head`, `time` | `u64` each: the version of the table after operation `head`, and when that was made. Every operation in the log after `head` makes the next |
| old versions | their number `u32`, and for each run of them five `u64`: manifest, log, first version, last version, time of the last. Oldest first |
| kept segments | their number `u32`, and for each file that only old versions use its id `u32` |
| tags | their number `u32`, and for each its version `u64`, the length of its name `u32` and the name. Sorted by name |

So an old version is a manifest and its log up to an operation, and opening one is opening the table as it was
then. In a manifest from before version 7, what was published counts as version 1. Times are microseconds since
1970, 0 where there is no clock.

A schema is the number of fields as `u32`, then for each field six `u32`s and its name: type (0 `Bool`,
1 `I64`, 2 `F64`, 3 `Str`, 4 vector, 5 `Bytes`), nullable, dimension, encoding tag, metric tag, name
length. `Bytes` is laid out as `Str` is everywhere, without having to be UTF-8; lists of labels may have a
list index below.

A type with 256 added has details after its name, as `u32`s unless said otherwise. They say what the
values mean to the caller:

| Kind | Type | What follows the kind |
|---|---|---|
| 0 none | any | |
| 1 integer | `I64` | bits (8, 16, 32, or 64 when unsigned), signed |
| 2 float | `F64` | bits: 16 or 32 |
| 3 date | `I64` | bits: 32 for days since 1970, 64 for milliseconds |
| 4 time of day | `I64` | unit: 0 seconds, 1 milli-, 2 micro-, 3 nanoseconds |
| 5 timestamp | `I64` | unit; length of the time zone and its name, empty for none |
| 6 duration | `I64` | unit |
| 7 decimal | `Bytes` | bits: 128 or 256; precision; scale as `i32` |
| 8 fixed length | `Bytes` | length |
| 9 struct | `Bool` | how many of the next fields are in it, at any depth |
| 10 list | `Bytes` | length of every list, 0 if they differ; the fields of an item, as a schema |
| 11 null | `Bool` | |
| 12 map | `Bytes` | sorted (0 or 1); the entry struct and its key and value fields, as a schema |

Then the number of notes the caller left on the field, and for each the length and text of its key and
of its value. Bindings keep an embedding function's JSON on its vector field under
`artery.embedding_function`; SpikeDB stores it as any other note and returns it unchanged.

A struct is stored as its fields, each a column named by its path, such as `address.city`. The struct
itself is a column of `true`, null where the whole struct is, and so are its fields there. A list is one
value: `pkg/core/cells.blood` has its bytes.

For a `Str` field that is not in a list the dimension's place holds its text rules (`spike.core.TextRules`): bit 0 the column
is picked for text search, 1 case is kept, 2 stems, 3 stop words are left out, 4 accents are folded, bits
5, 6, 12 and 14 what a word is (0 a run of letters and digits, 1 what is between spaces, 2 the
whole text, 3 every few characters, 4 a name in code), 7 to 11 the language (`spike.core.Language`), and 16 to
31 the length from which words are left out, 0 for none. Bit 15 says that the text index has positions, and
bit 13 that English stop words are LanceDB's: without it, "won" is one too. The encoding's place has more: for 3,
the fewest characters in bits 0 to 7, the most in 8 to 15, and in 16 whether only the start of the text counts; for 4,
in bits 0 to 3 whether names are split, digits split from letters, split names kept whole, and operators
words. Whatever else is set, the manifest is refused. The metric's place is 0, or one more than the
number of stop words the column has in place of its language's. Those come right after the field's name, ascending,
each a length and its bytes.
Every text index in the segments was built by its column's rules, so changing them rewrites those indexes
and the manifest in one step. Tables from before have 0 there, which is how they split text.

## Segment file (*built*)

| Bytes | Field |
|---|---|
| 0..8 | `ARTERY1\0` |
| 8..12 | version, 2 or 3 |
| 12..16 | number of sections |
| 16..20 | number of documents |
| 20..24 | zero |
| 24..32 | file length |
| 32..40 | XXH64 of bytes 0..32, then 40 to the end of the section table |
| 40..64 | zero |

The section table follows, 40 bytes an entry: kind `u32`, field `u32`, offset `u64`, length `u64`,
XXH64 of the section `u64`, zero `u64`. Sections start on 64-byte boundaries. Opening reads only the
header and table. Section checksums are checked on request, so readers bounds-check what they follow.

| Kind | Section | Owner |
|---|---|---|
| 1 | Schema | storage |
| 2 | Vectors | vector |
| 3 | Vector side data | vector |
| 4 | Graph | graph |
| 5, 6, 7 | Text terms, postings, norms | text |
| 8 | Column data | storage |
| 9 | Column validity | storage |
| 10 | Column value index | filter |
| 11 | Vector codes as made before kind 13, optional | vector |
| 12 | List index, optional | filter |
| 13 | Vector codes, optional | vector |
| 14 | Regions of a vector column, optional | vector |

`field` is the column's position in the file's own schema, 0 for the schema itself. Which column of the
table that is, the manifest says.

## Vectors (*built*)

A 64-byte header (encoding, metric, dimension and stride as `u32`; then the field number, plus one, of
the column whose equal values the graph links, or 0; then 1 if the rows are turned, or 0; then zeros), then one row per document. The stride rounds the row up to 64 bytes when that adds at most an eighth, otherwise to 4.
Side data is 8 bytes a row: `scale: f32`, `norm2: f32`. `norm2` is the squared length of
the row as stored: the sum of squares of the `F32` or `F16` values, `scale * scale * dot_i8(row, row)`
for `I8`, and for `Bit`, which has no length of its own, that of the original vector. Using the original
length for `I8` would leave L2 off by a share of the vectors' lengths, not of their distance.

| Tag | Encoding | Row |
|---|---|---|
| 0 | `F32` | values; scale is 1 |
| 1 | `F16` | values; scale is 1 |
| 2 | `I8` | `round(x / scale)`, where `scale = max(abs(x)) / 127`, or 1 if that is zero |
| 3 | `Bit` | bit `i % 8` of byte `i / 8` is set when `x[i] >= 0`; scale is 1 |
| 4 | `U8` | `x`, a whole number from 0 to 255; scale is 1 and `norm2` 0 |

`I8` vectors of 64 elements or more are turned before `scale` is worked out: `x` in the table above is then the
turned vector. Embeddings tend to have a few elements ten times larger than the rest, the same ones in every
row, and those would use up the 127 steps. Turning spreads them out and changes no length, distance or angle.
For `n` elements, with `m` the largest power of two up to `n`, it does this to elements `0..m` with `r = 0`,
then to elements `n - m..n` with `r = 1`, counting `i` from the start of each range:

1. Change the sign of element `i` if bit `i % 64` of word `i / 64` is set. Word `k` is that of the SplitMix64
   stream from seed `r`: with `z = r + (k + 1) * 0x9e3779b97f4a7c15`, then
   `z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9` and `z = (z ^ (z >> 27)) * 0x94d049bb133111eb`, all modulo 2^64, it
   is `z ^ (z >> 31)`.
2. Replace element `i` by the sum over `j` of element `j`, negated if `i & j` has an odd number of bits set,
   divided by `sqrt(m)`: the Walsh-Hadamard transform.

A reader must not count on `round` in the table: an element may hold any whole number from -127 to 127 near
`x / scale`. When a segment takes enough new rows, each element is rounded to the step that makes up for the
errors of the others along the directions in which the rows are longest (`pkg/vector/rounding.blood`), so that the errors
do less to a distance. `norm2` is that of the row as stored, as always.

A segment may hold rows from before version 3, which are not turned. Its header says so, and they are read
and searched as they are. Writing such rows into a new segment turns them, which rounds them once more; turned
rows are copied as they are.

For `I8`, `dot(a, b)` is about `scale_a * scale_b * dot_i8(a, b)`, and L2 is
`norm2_a + norm2_b - 2 * dot(a, b)`, clamped at 0.
For `Bit`, `dot(a, b)` is about `sqrt(norm2_a * norm2_b) * cos(pi * hamming(a, b) / dim)`, which is good
for ranking candidates but not for reporting. NaN, infinities and, for `F16`, values that round past
65,504 cannot be stored as `F16` or `I8`.

Metric tags are 0 L2, 1 cosine, 2 dot and 3 hamming, the number of bits that differ. `U8` goes with
hamming and nothing else does. Such a column has no vector codes.

## Vector codes (*built*)

Codes estimate distances by the metric in the vector header, well enough to pick the rows to score
exactly. They can be left out or rebuilt from the vectors at any time.

Before anything here is computed, a row or query is scaled to length 1 if the metric is cosine, and
turned as `I8` rows are (see "Vectors"). A 64-byte header comes first, all of it `u32`:

| Bytes | Field |
|---|---|
| 0..4 | bits per element, 1 to 4 |
| 4..12 | metric, dimension |
| 12..16 | stride |
| 16..20 | version of this layout, 1 |
| 20..24 | number of heads `k`, 0 or 32 |
| 24..64 | zeros |

Then the mean of the rows, `k` steps, and `k` axes of as many elements as a vector, all `f32`, zeros to a
multiple of 64, and one row per document:

| Part of a row | Contents |
|---|---|
| bit planes, lowest bit first | bit `i % 8` of byte `i / 8` belongs to element `i`; each is padded to 8 bytes |
| `gain`, `base`, `total` | three `f32` values |
| heads | `k / 2` bytes: head `j` is the low half of byte `j`, and head `j + 16` the high half |
| padding | zeros up to the stride |

The axes are directions of length 1, at right angles, that span those in which the rows vary most, turned
so that each has a like share of the variance. An axis of zeros is
unused. With `d` the row less the mean, head `j` has the level `h = floor(dot(d, axis[j]) / step[j]) + 8`,
kept within 0 to 15, which stands for `(h - 7.5) * step[j]` along that axis. The bits describe what the axes
leave: `r`, which is `d` less its part along each. The mean and axes come from a sample of the rows, and any
others would do, since rows and queries use the same ones.

With `s` the root mean square of `r`, element `i` has the code
`c = floor(r[i] / (step * s)) + 2^bits / 2`, kept within `bits` bits. `step` is 1, 0.996, 0.586 or 0.335
for 1 to 4 bits. `total` is the sum of the codes. With `u = c - (2^bits - 1) / 2` and
`g = dot(r, r) / dot(r, u)`, a query less the mean and the axes, `q`, has `dot(r, q)` of about `g * dot(u, q)`. `gain` is `-2 * g` for L2
and `-g` otherwise, and `base` is the part of the distance that depends only on the row: `dot(d, d)`
for L2, otherwise `-dot(d, mean)`. A row whose length is not finite has a NaN `base`, so it sorts last.

What a level stands for differs a little from `dot(d, axis[j])`. With `lost` the sum over the heads of
`dot(d, axis[j])` times that difference, `base` is less by `2 * lost` for L2 and by `lost` for cosine, which
makes up for it when the query is near the row. Readers add `base` whatever it holds. Sections written
before 25 December 2026 do without this, and most of what their axes hold may be on one of them.

The stride rounds a row up to 64 bytes when that adds at most an eighth, or a quarter if `k` is 0, and
otherwise not at all.

Sections of kind 11 say 0 for the version. They have no heads, and their rows and queries are not turned.
They are still read, and `optimize` writes kind 13.

## Regions (*built*)

Which of 1,024 parts of the space each row of a vector column is in, so that a search with a filter that
few rows pass can score only those near the query. It goes with a section of kind 13 that has heads, is written
for columns of at least 65,536 rows, and can be left out at any time.

| Bytes | Field |
|---|---|
| 0..4 | version of this layout, 1 |
| 4..8 | number of regions, 1,024 |
| 8..12 | number of heads, 32 |
| 12..16 | number of documents |
| 16..64 | zeros |

Then a center of 32 `f32` for each region, and a `u16` for each document: the region whose center is
nearest to what the levels of the row's heads stand for, `(h - 7.5) * step[j]`. A query is compared with the
centers by its `dot(q, axis[j])`, where `q` is the query less the mean. Any centers would do, since a search only takes the
regions in the order of their centers' distance until it has seen enough rows.

## Graph (*built*)

A 64-byte header, the layers from the bottom up, and 8 zero bytes. All fields are `u32`.

| Bytes | Field |
|---|---|
| 0..4 | layout: 0 HNSW, 1 Vamana |
| 4..8 | number of documents |
| 8..12 | `m`, 2 to 256 |
| 12..16 | entry: a slot in the top layer, or `0xffffffff` in an empty graph |
| 16..20 | number of upper layers, at most 8; Vamana has none |
| 20..24 | bits a neighbor takes: as many as the number of documents needs |
| 24..56 | slots in each upper layer, lowest first |
| 56..60 | version of this layout, 1; graphs from before there was one say 0 and are the same |
| 60..64 | `a`, cells for links within groups, 0 to 512 |

The bottom layer is one row of `2 * m + a` neighbors a document: up to `2 * m` of any kind, then an end
mark, then as many as fit that have the same value in the vector header's filter column. Without groups
`a` is 0. An upper layer of `n` slots is `n`
document numbers in ascending order, then `n` slots saying where each document is one layer down,
then `n` rows of `m` neighbors. Neighbors are slots in the same layer, which on the bottom layer are
document numbers. They are packed low bits first, each row starting on a whole byte, and all ones
ends a row early. Every document can be reached along the bottom
layer from the entry's document.

## Text index (*built*)

Terms are words as the column's text rules leave them: `pkg/text/tokenize.blood`, with English stems and
stop words in `stem.blood`, those of other languages in `languages.blood`, and accents in `fold.blood`.
Words by dictionaries depend on `data/spikedb-icu-1.dat` too, so what is in it never changes: other data gets another
name and a rule of its own. Changing what any rule does to a word changes the
format, and needs a new rule beside the old one.

- **Terms** (5): sorted by bytes, in front-coded blocks of 64, each LZ4 if that is shorter. A table
  of blocks and their first terms comes first, so a lookup reads one block. A term has the number of
  documents and the place of its postings. Layout in `pkg/text/terms.blood`.
- **Postings** (6): for each term, ascending documents with counts, bit-packed in blocks of 128. Lists
  of 128 or more start with an entry for each block: its last document, where it is, its bit widths,
  and three pairs of count and length norm that bound every score in it. A term in a sixth of the
  documents or more has four bits for every document instead, with the count, and the same bounds for
  every 4,096 documents. Layout in `pkg/text/build.blood`.
- **Norms** (7): the exact number of tokens in the segment as a `u64`, the layout of the postings as a
  `u32` (1, or 2 with positions), a zero `u32`, then a byte for each document that gives its length to within about 3%.
  Mapping in `pkg/text/norms.blood`. Postings of layout 0, which had blocks for every term, are still
  read.

No score is stored, so `k1`, `b` and the table-wide statistics can change without rebuilding.

## Scalar columns

- `Bool`: one byte a row, 0 or 1.
- `I64`, `F64`: eight bytes a row.
- `Str`: a `u32` end offset a row, then the UTF-8 bytes.
- `Bytes`: the same layout as `Str`, without UTF-8; lists and maps store their items in these bytes
  as `pkg/core/cells.blood` defines.
- Validity: a bit a row in `u64` words, low bit first, as in `DocBits`. No section means no nulls.

## Column value index (*built*)

Which rows hold which values, so that a filter need not read the column. Version `u32` (2), key type
`u32` (0 `Bool`, 1 `I64`, 2 `F64`, 3 `Str`), documents `u32`, bins `u32`, then a table of 40-byte
entries:

| Bytes | Field |
|---|---|
| 0..8 | offset in the section of a bitmap of rows |
| 8..12 | its length in bytes |
| 12..16 | number of rows in it |
| 16..24, 24..32 | the entry's lowest and highest value |
| 32..36, 36..40 | for `Str`, their lengths in bytes; otherwise 0 |

The first entry is the null rows. Then comes a bin for each distinct value, in order, or for each run
of neighboring values once there are more than 1,024. Then come the cuts: one before bin 64, one
before bin 128 and so on, each holding all the rows in the bins before it. The first entry and the cuts
have no values. No row is in two bins, so the rows of a range of bins are the difference of two cuts,
give or take the bins between them and the ends of the range.

Version 1 had a bitmap for every 64 bins in place of the cuts. It is still read, without them.

Bitmaps are in the portable [Roaring format](https://github.com/RoaringBitmap/RoaringFormatSpec). A
`Str` value is the offset of its text in the section. A number is an `i64` key that sorts as the value
does: `Bool` is 0 or 1; `F64` is 0 for either zero, the largest `i64` for NaN, and otherwise the bits
without the sign, negated if the value is negative.

## List index (*built*)

Which rows have an item in their list, for `array_has`, `array_has_any` and `array_has_all`. Lists of `Bool`, whole
numbers, dates, times and texts have one when the segment has at most 134 million items, counting a repeated item
once a row. Without it the lists are read.

The layout is that of a column value index, with version 1, key type 4, and the bytes of an item as its value, as
`pkg/core/cells.blood` has them, without the length of a text. Their order is that of the bytes. The entries are the null rows, the bins,
and the rows with a null in their list; there are no cuts. A row is in the bin of each of its items, once. A
bin whose lowest and highest value are the same has only that. Past 1,024 distinct items, neighboring ones share
a bin until it has 128 rows, and a filter reads the lists of those rows.

## Log frame (*built*)

Payload length `u32`, kind `u32`, sequence `u64`, XXH64 `u64` over the first 16 bytes and the payload,
then the payload, zero-padded to 8 bytes.
## Log (*built*)

A 40-byte header: `ARTERYW\0`, version `u32` (2), zero `u32`, `base` `u64`, `sealed` `u64`, and XXH64 of
those 32 bytes. Frames follow. The first has sequence `base + 1` and the rest count up from there;
those up to `sealed` were flushed before the file was published.

| Kind | Operation | Body |
|---|---|---|
| 1 | Insert | rows `u32`, then for each column: 1 and its validity or 0 (`u32`), data length `u64`, data |
| 2 | Delete | count `u64`, then row ids `u64` |
| 3 | Change | as a delete, then as an insert: both happen or neither |

A payload is `durable` `u64`, `time` `u64`, the body, zeros to a multiple of 8, and the mark `ARTERYOP`. `durable` is
the last sequence that was on stable storage when the frame was written. `time` is when that was, in
microseconds since 1970, or 0 if the writer had no clock. Columns are laid out as in
segments, except that vectors are always `f32` values with no padding.

A log of version 1 has no times and no operation 3. It is read, and written anew as version 2 before
anything is added to it.

At the first bad frame, where sequence `s` should be, the log is damaged and does not open if any later
frame has `durable >= s`, if `s <= sealed`, or if nothing is missing: the file ends in the mark and no
512-byte sector of what is left ends in a zero byte. Otherwise a crash cut the write short, and the log
ends there.

A note is 24 bytes: `ARTERYOK`, a sequence `u64`, and XXH64 of those 16. It says that every operation up
to the sequence was flushed, and is written once that is true. It is never flushed itself, and one that
is missing or damaged says nothing. There is one after the last frame, where the next frame goes over
it, and closing a table leaves one in `wal-<n>.end`.

So a log is also damaged at sequence `s` if a note with `s` or more lies anywhere after the bad frame, or
in `wal-<n>.end`. The damage that can still pass for an unfinished write is to the last frame when the
process or the power went before its note was written, or before the note reached the disk.
