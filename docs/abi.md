# C ABI, version 1

The contract `artery.capi` exports and every binding calls.
`tools/build.sh` writes the real header to `target/artery.h`.

- Functions return `0` or an `artery.core.Error` code (`Error.code`), and never unwind. `100` means a
  bad handle. `101` means the call ran out of memory or hit a bug in the library: it changed nothing or
  finished its change, its locks are free, and the table can still be used, but what it had allocated
  is not freed. Other traps return 0 with outputs untouched, so callers that get `0` with a zero
  handle or length check `blood_last_trap_code()`.

| Code | Meaning |
|---|---|
| `0` | success |
| `1` | `Invalid`: unusable argument, option, name or batch |
| `2` | `Dimension`: vector length does not match the column |
| `3` | `Parse`: expression does not parse or type-check |
| `4` | `NotFound` |
| `5` | `Exists` |
| `6` | `Corrupt`: stored bytes fail validation |
| `7` | `Version`: written by a newer format version |
| `8` | `Io` |
| `9` | `Locked`: open for writing elsewhere |
| `10` | `Poisoned`: reopen the table after an earlier failed write |
| `11` | `Unsupported`: declared but not built |
| `100` | bad handle |
| `101` | out of memory or internal error; library remains usable |
- Strings are UTF-8 pointer and length. Handles are nonzero `uint64_t`.
- Rows cross as Arrow IPC streams, in both directions, which Python, Node and browsers all read
  without extra code. The library copies incoming rows; results are read in place until freed.
- Handles work from any thread, and from several at once. On one table, searches run side by side, as
  many as there are cores, together with one write and one `artery_table_optimize`,
  `artery_table_create_index` or `artery_table_verify`; more wait. `artery_last_error` belongs to the
  calling thread.
- Any number of handles and processes can have a table open and write to it. Every call sees what was
  written before it began. Writers take turns through a lock on the table's `LOCK` file, which works on
  local disks, not on every network file system. In a browser one page, and on Windows one process,
  has a table open at a time: there a second open fails `9`, and on Windows a table that a call answered
  `101` on stays locked until the process ends.
- `artery_replace_table` is `artery_create_table` for a name that may be taken. A crash or a failure
  leaves the old table or the new one, whole. Handles that have the old one open show the new one, and
  its columns, from their next call on; where only one can have a table open, it fails `9` while one
  has. A table too damaged to open, or written by a later version, is dropped first, so then a crash in
  between leaves none. Until it is done the disk holds both.
- A table tidies itself: once 10,000 rows wait for `artery_table_optimize`, added or deleted, or a version
  is older than 8 days when something is written, a thread of the library does what that call does. It uses one core, or all while
  another call waits for it to end, and searches and writes go on. Like the call, it makes a version and
  gives rows other ids. Closing the table waits only if it is writing its result, and drops the work otherwise.
  Opening a table and reading it removes no versions. After a failure, as on a full disk, it tries again when twice as many rows wait. `artery_set_auto_optimize`
  with 0 turns this off for tables that are created or opened through `db` afterwards. Tables on Windows and
  in browsers never do it, and in browsers the function fails `11`.
- Opening a table checks the log, manifest and segment headers but not each segment's sections. `artery_set_verify_on_open`
  with a non-zero value makes tables opened through `db` afterwards read every live segment and check every section
  checksum during `artery_open_table` (and old versions or branches opened from them), failing `6` (`Corrupt`) at once if
  any section is damaged. It is off by default so opening stays fast; `artery_table_verify` checks a table that is
  already open, with the same result. In browsers the function fails `11`.
- After `fork`, a table the parent opened fails `1` in the child, for everything but
  `artery_table_close`, which frees it there and leaves the parent's table and lock alone.
- An empty filter counts every row in `artery_table_count`, and an empty query or options string means
  all defaults.

```c
uint32_t artery_abi_version(void);

/* The last failure on this thread. Returns the full length, writing at most cap bytes. */
size_t  artery_last_error(uint8_t *out, size_t cap);

int32_t artery_connect(const uint8_t *path, size_t path_len, uint64_t *db);
/* Like artery_connect, with a URI and a JSON object of storage options. */
int32_t artery_connect_with(const uint8_t *uri, size_t uri_len,
                            const uint8_t *options_json, size_t options_len, uint64_t *db);
int32_t artery_disconnect(uint64_t db);
int32_t artery_set_auto_optimize(uint64_t db, uint32_t on);
int32_t artery_set_verify_on_open(uint64_t db, uint32_t on);
int32_t artery_table_names(uint64_t db, uint64_t *result);            /* JSON array */
int32_t artery_create_table(uint64_t db, const uint8_t *name, size_t name_len,
                            const uint8_t *arrow, size_t arrow_len, uint64_t *table);
int32_t artery_replace_table(uint64_t db, const uint8_t *name, size_t name_len,
                             const uint8_t *arrow, size_t arrow_len, uint64_t *table);
int32_t artery_open_table(uint64_t db, const uint8_t *name, size_t name_len, uint64_t *table);
int32_t artery_drop_table(uint64_t db, const uint8_t *name, size_t name_len);

int32_t artery_table_close(uint64_t table);
int32_t artery_table_schema(uint64_t table, uint64_t *result);        /* Arrow, no batches */
int32_t artery_table_add(uint64_t table, const uint8_t *arrow, size_t arrow_len);
int32_t artery_table_delete(uint64_t table, const uint8_t *where, size_t where_len, uint64_t *deleted);
/* `arrow` is one row with a value for each column to set, or empty. Results are JSON, as below. */
int32_t artery_table_update(uint64_t table, const uint8_t *options, size_t options_len,
                            const uint8_t *arrow, size_t arrow_len, uint64_t *result);
int32_t artery_table_merge(uint64_t table, const uint8_t *options, size_t options_len,
                           const uint8_t *arrow, size_t arrow_len, uint64_t *result);
/* `arrow` has no rows, only fields, or is empty. */
int32_t artery_table_change_columns(uint64_t table, const uint8_t *options, size_t options_len,
                                    const uint8_t *arrow, size_t arrow_len);
int32_t artery_table_count(uint64_t table, const uint8_t *where, size_t where_len, uint64_t *rows);
int32_t artery_table_optimize(uint64_t table);
int32_t artery_table_verify(uint64_t table);

/* Versions. See below. */
int32_t artery_table_version(uint64_t table, uint64_t *version);
uint64_t artery_last_version(void);
int32_t artery_table_versions(uint64_t table, uint64_t *result);      /* JSON */
int32_t artery_table_open_version(uint64_t table, uint64_t version, uint64_t *old);
int32_t artery_table_restore(uint64_t table, uint64_t version);
int32_t artery_table_tag(uint64_t table, const uint8_t *options, size_t options_len);
int32_t artery_table_clean(uint64_t table, uint64_t age, uint64_t *result);                 /* JSON */
int32_t artery_table_optimize_only(uint64_t table);

/* Branches. Handles are scoped to a branch; see below. */
int32_t artery_table_current_branch(uint64_t table, uint64_t *result);              /* JSON */
int32_t artery_table_branches(uint64_t table, uint64_t *result);                    /* JSON */
int32_t artery_table_create_branch(uint64_t table, const uint8_t *options, size_t options_len,
                                   uint64_t *branch);
int32_t artery_table_checkout_branch(uint64_t table, const uint8_t *options, size_t options_len,
                                     uint64_t *branch);
int32_t artery_table_delete_branch(uint64_t table, const uint8_t *name, size_t name_len);
int32_t artery_table_branch_diff(uint64_t table, const uint8_t *options, size_t options_len,
                                 uint64_t *result);                                 /* JSON */
int32_t artery_table_branch_cherry_pick(uint64_t table, const uint8_t *options, size_t options_len,
                                        uint64_t *result);                          /* JSON */

int32_t artery_table_create_index(uint64_t table, const uint8_t *options, size_t options_len);
int32_t artery_table_index_stats(uint64_t table, const uint8_t *name, size_t name_len,
                                 uint64_t *result);                       /* JSON */
int32_t artery_table_search(uint64_t table, const uint8_t *query, size_t query_len,
                            uint64_t *result);                        /* Arrow */
/* The same, with the query vector as `dim` floats in place of the JSON's "vector". */
int32_t artery_table_search_vector(uint64_t table, const uint8_t *query, size_t query_len,
                                   const float *vector, size_t dim, uint64_t *result);
/* The same for several vectors of `dim` floats, one after another. `floats` is how many in all. */
int32_t artery_table_search_many(uint64_t table, const uint8_t *query, size_t query_len,
                                 const float *vectors, size_t floats, uint64_t dim, uint64_t *result);
/* For languages that run one thread at a time. See below. */
int32_t artery_table_search_turn(uint64_t table, const uint8_t *query, size_t query_len,
                                 const float *vector, size_t dim, uint64_t *result);
void    artery_end_turn(void);
int32_t artery_result_array(uint64_t result, const uint8_t *columns, size_t columns_len, uint64_t out);

const uint8_t *artery_result_data(uint64_t result, uint64_t *len);
int32_t artery_result_free(uint64_t result);
```

## Connections and storage options

`artery_connect` opens a local directory, keeping its original behaviour. On native builds, both it and
`artery_connect_with` accept a local path, a `file:///abs/path` (or `file://localhost/abs/path`) URI, or an
`s3://bucket/prefix` database. Percent escapes in `file://` paths such as `%20` are decoded.
`artery_connect_with` also takes the JSON object of storage options described below; `artery_connect`
uses the environment defaults.

For `s3://` databases, `artery_connect_with` takes a JSON object in `options_json` (an empty string or `{}`
uses defaults). Supported keys:

- `endpoint` (or `endpoint_url`, `aws_endpoint`, `aws_endpoint_url`): base URL, such as
  `http://127.0.0.1:9000`; `AWS_ENDPOINT_URL`, `AWS_ENDPOINT` and `AWS_ENDPOINT_URL_S3` are the
  environment fallbacks.
- `aws_region` (or `region`, `AWS_REGION`, `AWS_DEFAULT_REGION`), default `us-east-1`.
- `aws_access_key_id` (or `access_key_id`, `aws_access_key`, `AWS_ACCESS_KEY_ID`),
  `aws_secret_access_key` (or `secret_access_key`, `aws_secret_key`, `AWS_SECRET_ACCESS_KEY`) and
  `aws_session_token` (or `session_token`, `aws_security_token`, `AWS_SESSION_TOKEN`).
- `allow_http` (or `aws_allow_http`, default `false`), `virtual_hosted_style_request`
  (or `aws_virtual_hosted_style_request` / `virtual_hosted_style`, default `true` for the AWS endpoint
  and `false` for a custom endpoint), `skip_signature` (or `aws_skip_signature`; requests without
  credentials are unsigned too), `max_retries` (or `aws_max_retries`), `timeout_ms` (or
  `aws_timeout_ms`), `list_page_size`, `multipart_threshold` and `part_size` (or `multipart_part_size`).
- `cache_dir`: the local mirror of the table's S3 files (segments, manifests, logs and cached heads),
  which searches map and read at native `mmap` speed. Without it, the cache lives under
  `$TMPDIR/arterydb-s3-cache/<hash>`; the hash is deterministic from endpoint, bucket, prefix and table.
  Downloads are atomic, so processes may share one cache directory.

Every write on S3 is linearizable across processes: writers take a conditional lease on the table's
`LOCK` object, publish new immutable `seg-*`, `wal-*` and `MANIFEST-*` objects, and replace `CURRENT`
(or `BRANCH-<name>`) with an ETag `If-Match` conditional PUT. On `412 Precondition Failed` the head is
refreshed and the operation retried (bounded with jitter). Creating a table claims `CURRENT` with
`If-None-Match: *`, so concurrent creation fails `Exists` instead of racing. Warm `refresh` sends
`If-None-Match` with the cached ETag and gets a fast `304 Not Modified` when nothing changed.

On WebAssembly `artery_connect_with` fails `Unsupported` (`11`). The JavaScript binding resolves a
`file://` URI to a local path before calling `artery_connect`; `s3://` fails with `Unsupported` and the
message "S3 storage is not supported on WebAssembly". No S3, HTTP, TLS or XML code is linked into the
WebAssembly module.

## Many searches

`artery_table_search_many` answers with a stream that has a batch of rows for each vector, in their order. All of
them see the same rows. It runs on the calling thread, so a large list is best divided over a few.

A search takes about as long as Python takes to read its result, and only one of its threads can do that at a
time, so with several most of the time went into waking each other up. Three functions are for that, and for any language that runs one thread at a time:

- `artery_table_search_turn` is `artery_table_search_vector`, or `artery_table_search` if `dim` is 0. It lets
  no more threads search at once than there are cores, each for a few milliseconds if more want to, and
  returns when it is this thread's turn to read. Call it without the language's lock.
- `artery_end_turn` ends the turn. Call it on the same thread once the result is read, and also after a failure. A turn that
  lasts over a millisecond no longer holds up others, so nothing hangs if this is never called.
- `artery_result_array` copies a result of either search function that takes one vector or none to an `ArrowArray`
  of [Arrow's C data interface](https://arrow.apache.org/docs/format/CDataInterface.html), whose address is
  `out`: a struct of the result's columns at the places in `columns`, each 4 bytes, little-endian, and none twice. It fails `1` for
  other places or when the result is not an Arrow stream. The array outlives the result, which still has to be freed, and its schema is the first message
  of `artery_result_data`.

In the WebAssembly module, `artery_end_turn` does nothing and the others fail `11`.

## Arrow types

| In | Stored and returned as |
|---|---|
| `Bool` | `Bool` |
| `Int8` to `Int64`, `UInt8` to `UInt64` | the same |
| `Float16`, `Float32`, `Float64` | the same |
| `Date`, `Time`, `Timestamp`, `Duration` | the same |
| `Decimal` of 128 or 256 bits, `FixedSizeBinary`, `Null` | the same |
| `Utf8`, `LargeUtf8` | `Utf8` |
| `Binary`, `LargeBinary` | `Binary` |
| `FixedSizeList<Float32>`, `FixedSizeList<UInt8>` | a vector: the same, child field `item` |
| `Struct` | the same; its fields are nullable if it is |
| `List`, `LargeList` of any of these | `List` |
| `FixedSizeList` of any other of these | the same |
| `Map` | the same (`keysSorted` preserved) |

`artery_table_add` also takes integers and floats of another width than the column's, if the values fit,
and `Null` for any nullable column. A struct may leave out nullable fields. Filters and `select` name a
field of a struct by its path, `address.city`. Filters can compare numbers (including unsigned 64-bit
integers and exact 128/256-bit decimals), text, binary bytes (including `X'...'` hex literals), booleans,
dates and times, and look into lists and maps (`element_at`); on other columns they can only ask `IS NULL`.
Either kind of vector inside a list is a list, not a vector.

NaN and infinities are refused in vectors, as are values over 65,504 in an `f16` column. One text may
have up to 1 GB, one call 4 GB, and a string column 4 GB between two calls of `optimize`.
A table can hold more than that: `create_index` and `optimize` divide it over several segments.

Anything else fails `Unsupported`, and so do compressed and dictionary-encoded streams. A vector
field's metadata sets how it is stored, and `artery_table_schema` returns the same keys:

- `artery.encoding`: `f32` (default), `f16`, `i8` or `bit`; always `u8` for vectors of `UInt8`
- `artery.metric`: `l2` (default), `cosine` or `dot`; always `hamming`, the number of bits that
  differ, for vectors of `UInt8`

A search result's `_rowid` is `UInt64` and its score column `Float32`. A `_rowid` holds until the next
`optimize`, `create_index` or `delete`.

## Changing rows

`artery_table_update` takes `{"where": "id = 3"}`, and changes every row without one. It answers
`{"updated": 1}`. In place of the Arrow row, which is then empty, `"set": {"price": "price * 0.9"}` gives SQL
expressions for the columns to set. They see each row as it was. Runtime arithmetic errors such as division
or modulo by zero in `"set"` expressions are evaluated lazily: if zero rows match, the call returns `0`
without error and leaves the version unchanged.

`artery_table_merge` compares the rows it is given with those of the table, on the columns `on`:

```json
{
  "on": ["id"],
  "update": true,
  "insert": true,
  "delete": true,
  "delete_where": "tag = 'draft'"
}
```

`update` replaces the rows of the table that match a new one, except in columns the new rows lack.
`update_where` says which of them, as in `"target.version < source.version"`: `target` is the row in the
table and `source` the new one. Several new rows left for one row of the table fail `1`. `insert` adds the new rows that match nothing, with
nulls in columns they lack. `delete` deletes the rows of the table that match no new one, or those of
them that `delete_where` keeps. All three are off when left out, and one has to be on. Nulls match nothing.
It answers `{"updated": 2, "inserted": 1, "deleted": 0}`.

Each call happens completely or not at all, also in a crash. A changed row gets another `_rowid`.

## Changing columns

`artery_table_change_columns` takes one of these, and leaves the rows, their order and their `_rowid` as they are:

- `{"add": {"total": "price * amount"}}` adds columns worked out by SQL expressions, which see the columns
  from before the call. An existing name fails `1`.
- Empty options and an Arrow schema add its fields, null in every row, so they must be nullable.
- `{"drop": ["tag", "address.city"]}` drops columns, or parts of a struct.
- `{"alter": [{"path": "id", "rename": "key", "nullable": false, "type": "0"}]}` changes columns. All but `path` may
  be left out, though not all three. `type` is the name of the field in the Arrow schema that has the new type.

A type can change to another width of integer (checking signed/unsigned bounds for `UInt64`) or of float,
a decimal to another width, precision or scale (failing `1` if scaling down would leave a remainder or
overflow precision/width), a list of numeric scalars to another width of the same kind (`Int` to `Int` or
`Float` to `Float`, rejecting cross-kind changes), a vector to another `artery.encoding`, and a time to
another unit, or between date and timestamp. Floats are rounded. Anything else that does not fit, such as a
number too large or a timestamp with a time of day that is to become a date, fails `1` and changes nothing.

Stored rows are not written again: only a new column is, in a file of its own. The space of dropped columns
comes back when they are a fifth of a segment and `optimize` runs.

## Versions

A new table has version 1, and each call that changes it makes the next: `add`, `delete`, `update`, `merge`,
`change_columns`, `create_index`, `restore`, replacing the table, and `optimize` if it had something to do. Calls
that find nothing to change make none. `artery_last_version` is the version this thread's last successful call on
a table left it at, and so the one a write made.

- `artery_table_versions` answers `{"versions": [[1, 1766590000000000]], "tags": {"before-import": 1}}`: every
  version that can still be read, oldest first, with its time in microseconds since 1970, and the tags.
- `artery_table_open_version` opens an old version as a table of its own, to be closed like any other. It
  answers every question as the table did then, and calls that would change it fail `1`. It fails `4` if there is no
  such version. Once open it stays readable, whatever happens to the table.
- `artery_table_restore` makes the table what it was at a version, columns and indexes too, as a new version. It
  copies no segments.
- `artery_table_tag` takes `{"tag": "before-import", "version": 3}`. A name has letters, digits, `_`, `-` and `.`, and
  one that is taken fails `5` unless `"move": true`. Without `version` the tag goes. Tags make no version.
- `artery_table_clean` removes the versions older than `age` microseconds, and the files that only they use. The
  newest stays, and so do those with a tag. It answers `{"versions": 5, "bytes": 1048576}`. The versions made
  between two calls that publish, such as `optimize`, share a log, and go together once the last is that old.

**Old versions take space.** Deleted, changed and rewritten rows stay on disk until the versions that have them
are cleaned up. `artery_table_optimize`, which tables also run by themselves, begins by removing those older than 7 days;
`artery_table_optimize_only` does not. To keep untagged ones longer, turn `artery_set_auto_optimize` off. For no history at all, call `artery_table_clean` with an age of 0 before
and after it.

In the WebAssembly module only the newest version is kept, and its number can be asked. The rest fails `Unsupported`.
The history of a table that was copied there from elsewhere goes with the next publish.

## Branches

A branch is a copy-on-write fork of a table. Its handle is a table handle scoped to that branch:
reads and writes through it see and change only that branch's head, while segments are shared with
main and other branches. Main is the default branch; `artery_table_current_branch` answers its name
as JSON (`null` for main, or `"name"` for a branch).

- `artery_table_branches` answers a JSON object mapping branch name to
  `{"parent_branch": null|"name", "parent_version": 1, "manifest_size": 123}`. Main is not listed.
- `artery_table_create_branch` takes `{"name": "dev", "from_ref": "main", "from_version": 2,
  "from_tag": "tag"}`; all but `name` may be left out. `from_ref` defaults to main, `from_version`
  to its latest version, and `from_tag` cannot be combined with the other two. It answers a new
  writable handle scoped to the branch, initially at the fork version.
- `artery_table_checkout_branch` takes `{"name": "dev", "version": 3}` and answers a new handle
  scoped to that branch. With `version`, the handle is pinned read-only to that version, like an old
  version of the branch; without it, it tracks the branch head and is writable. `"main"` checks out
  the main branch.
- `artery_table_delete_branch` deletes a branch by name. `"main"` and a branch still referenced as
  another branch's parent fail `1`; a missing branch fails `4`.
- `artery_table_branch_diff` takes `{"branch": "dev"}` and answers JSON with `branch`,
  `parent_branch`, `base_version`, `branch_version`, `main_version`, `schema_changed`, `rows_added`,
  `rows_deleted`, `conflict` and `reason` (`null` when there is none). It compares the branch's
  changes since its fork point with main's head; a schema divergence or a deleted row main no longer
  has is a conflict.
- `artery_table_branch_cherry_pick` takes `{"branch": "dev", "dry_run": false}` and applies the
  branch's delta to main in one step, or previews it with `dry_run`. It answers JSON with `status`
  (`"applied"`, `"dry_run"` or `"failed"`), `reason`, `branch`, `parent_branch`, `base_version`,
  `branch_version`, `main_version`, `version`, `schema_changed`, `rows_added`, `rows_deleted`,
  `rows_updated` and `conflict`. A conflicting cherry-pick resolves with `status: "failed"` rather
  than failing the call. `artery_table_version` and `artery_table_versions` on a branch handle
  describe that branch's history; `artery_table_open_version`, restore, tags and cleaning stay on
  the branch the handle is scoped to.

In the WebAssembly module branches are not built: these functions fail `11` (`Unsupported`).

## Index options

`{"column": "vector", "metric": "cosine", "encoding": "i8"}`. `column` may be left out when there is
one vector column, and the other two keep their value when left out. The call rebuilds the index
before it returns, so the table must have rows; for an empty one, set the field metadata instead.

`"filter_column": "tag"` names a column that searches often filter on with `=`. The graph then links
rows with equal values there, which makes those searches faster, takes about 60 bytes a row and slows
the build. It is off by default, stays on through later calls, and `""` turns it off.

For a string column, `{"column": "text", "text": {}}` picks it for text search and splits its text by the
rules given, each of which may be left out:

| Key | Default | Meaning |
|---|---|---|
| `words` | `"letters"` | A word is a run of letters and digits. `"spaces"`: whatever is between spaces. `"whole"`: the whole value. `"grams"`: every few characters. `"code"`: a name in a program, of letters, digits and `_`. `"icu"`: by Unicode's rules, and by dictionaries for Chinese, Japanese, Thai, Lao, Khmer and Burmese; stop words are then those of every language. `"icu_split"`: those cut again at all but letters and digits. |
| `language` | `"english"` | What `stem` and `drop_stop_words` go by: also `arabic`, `danish`, `dutch`, `finnish`, `french`, `german`, `greek`, `hungarian`, `italian`, `norwegian`, `portuguese`, `romanian`, `russian`, `spanish`, `swedish`, `tamil` and `turkish`. The WebAssembly module has English only and fails `Unsupported` for others. |
| `lower_case` | `true` | Upper and lower case match. |
| `stem` | `true` | Forms of a word match: "refund" and "refunds". |
| `drop_stop_words` | `true` | Leaves out common words such as "the". |
| `fold_accents` | `true` | "cafe" matches "café". |
| `stop_words` | | A list of words to leave out in place of the language's. They are compared with words as they are after `lower_case` and `stem`: `"run"` leaves out "running", and `"running"` nothing. |
| `positions` | `false` | Stores where each word is, which phrases need, for about 60% more room. Not with `"grams"`. |
| `max_len` | `40` | Leaves out words of this many bytes or more. `0` keeps all; at most 65535. |
| `min_gram`, `max_gram` | `3`, `3` | With `"grams"`: the fewest and most characters in a word. |
| `prefix_only` | `false` | With `"grams"`: only those the text starts with. |
| `split_names` | `false` | With `"code"`: `parseHTTP2` is also `parse`, `HTTP` and `2`. |
| `split_digits` | `true` | With `"code"`: whether that splits digits from letters. |
| `keep_whole` | `true` | With `"code"`: whether a name that is split is a word itself too. |
| `operators` | `false` | With `"code"`: whether operators such as `->` are words. |

The last two take the dictionaries, 4 MB, from the file `arterydb-icu-1.dat` in the directory the library is in, and
only when a table that uses them is indexed or its text is searched. If the file is missing or not the right one,
that call fails `Unsupported` or `Invalid` and changes nothing; the rest of the table goes on working. Ship the
file and `arterydb-icu-1.LICENSE.txt` with the library. The WebAssembly module fails `Unsupported`.

The defaults are also what a new table has before any call. A table from before there were rules matches
words that differ only in case, until this call. It takes empty tables too, and later calls replace the rules.

`{}` rebuilds every index from the stored rows, also in a table without a vector column. It does not
read the old indexes, so it repairs a damaged one.

`artery_table_index_stats` looks up an index by column name or `<column>_idx` and returns JSON:
`{"found":false}` if no indexed column matches (including `UInt64`, bytes, fixed-size binary, decimal, null, struct,
map, and unindexed lists), or
`{"found":true,"name":"v_idx","column":"v","index_type":"Graph","distance_type":"cosine","encoding":"i8","num_indexed_rows":10,"num_unindexed_rows":2,"num_indices":1}`.
`index_type` is `"Graph"` (vectors), `"FTS"` (strings), `"LabelList"` (indexed lists), or `"BTree"`
(other scalars). `distance_type` and `encoding` are set for `"Graph"` and `null` otherwise.

## Damage

Opening a table checks its log, its manifest and the header of every segment, but not the rows and
indexes inside segments: **a search can return damaged rows, or miss some, without an error**.
`artery_table_verify` reads the whole table and fails `6` if any of it is damaged, spreading the section
checks over the cores where there are several. `artery_table_optimize` and `artery_table_create_index`
fail `6` rather than copy damaged rows. Index options of `{}` repair damaged indexes; damaged rows have
to come from a copy.

## A full disk

A call that runs out of space fails `8` and changes nothing. To make room, delete rows:

- Dropping a table needs no space.
- `artery_table_clean` needs a few KB, and frees what only old versions use. Deletes free nothing without it.
- Deleting every row, or every row of a segment, needs about 16 KB if at least 1,024 rows go. Rows added since
  the last `artery_table_optimize` are then written again, so it needs room for those that stay.
- Other deletes need 8 bytes a row, and then `artery_table_optimize`, which needs room for the rows it writes
  again: at most those that are left.

## Query JSON

The fields of `artery.core.Query`, all optional:

```json
{
  "vector": [0.12, 0.84],
  "vector_column": "vector",
  "text": "memory mapped",
  "text_column": "text",
  "filter": "tag = 'systems'",
  "limit": 10,
  "metric": "l2",
  "ef": 64,
  "fusion": {"rrf": {"k": 60}},
  "select": ["id", "text"],
  "compute": {"days": "hours / 24", "closeness": "1 - _distance"},
  "postfilter": false,
  "return_score": "relevance",
  "order_by": ["id", {"column": "days", "ascending": false, "nulls_first": false}]
}
```

`ef` is how many candidates a search keeps: more find more of the true nearest, more slowly. With a filter
that few rows pass, it also sets how many of them are scored.

`metric` is `l2`, `cosine` or `dot`, or `hamming` for a vector of `UInt8`, whose query is whole numbers
from 0 to 255. `fusion` is `{"rrf": {"k": 60}}` or `{"linear": {"weight": 0.7}}`.
`postfilter` applies `filter` after ranking instead of before, so vector, text and hybrid queries rank
all live rows first and then keep only matching results.
`return_score` is `"relevance"` (default) or `"all"`. With `"all"` on a hybrid query, results carry
nullable `_distance` and `_score` (`Float32`, null when a row came from only one leg) alongside
`_relevance_score`, and computed columns may reference any of the three.
`order_by` is an array of column names or expressions, each either a string (ascending, nulls last) or
`{"column": "...", "ascending": true, "nulls_first": false}`. It may reference `_rowid`, score columns,
computed columns, SQL expressions, or table columns omitted from `select`. For unranked scans all
matching rows are sorted before `limit` is applied; for ranked searches the top `limit` results are
re-ordered. Floats sort `NaN` last; vectors, structs, lists and maps are refused with `1`.
Without `text_column` the string columns picked by a `text` index are searched, or all when none is, and a row gets its best column's score.

`text` may also be one of these, each with an optional `"column"`:

- `{"match": "quick fox", "boost": 1, "operator": "or", "fuzziness": 0, "prefix_length": 0, "max_expansions": 50}`:
  what a string means, with the defaults. `boost` multiplies the scores, and `"and"` finds rows with all the words.
  `fuzziness` is how many characters of a word may be put in, left out or changed, but for the first `prefix_length`.
  With more than 0 the words are compared as they are written with those of the index, which may be stems.
  At most `max_expansions` words are looked for instead, the first by the alphabet.
- `{"phrase": "quick fox", "slop": 0}`: rows where the words follow each other, each with up to `slop` more before
  it. A stop word stands for any word. The column needs `positions`, or the call fails `1`. A string in double
  quotes, `"\"quick fox\""`, is a phrase too.
- `{"combined": "quick fox", "columns": ["title", "body"], "boosts": [1, 1], "operator": "or"}`:
  scores `columns` as a single BM25F virtual field (`k1 = 1.2`, `b = 0.75`), with `boosts` optional
  (defaulting to `1` per column; every boost must be at least `1`). `"and"` requires each unique query
  term to appear in at least one listed column of the row. All listed columns must be strings sharing the
  same tokenizer rules (ignoring `picked` and `positions`).

or put several of them, or strings, together:

- `{"best_of": [..]}`: rows of any, each with its best score.
- `{"must": [..], "should": [..], "must_not": [..]}`: rows that every `must` finds, or without one any `should`, and
  no `must_not`. The scores of the first two are added up.
- `{"positive": .., "negative": .., "negative_boost": 0.5}`: the rows of `positive`, less `negative_boost` times the
  score that `negative` gives them.

`"select": []` returns no table columns, and a query with neither `vector` nor `text` returns rows in
storage order unless `order_by` is given. Results carry the selected columns, then the computed ones in the order given, then `_rowid`,
then `_distance`, `_score` or `_relevance_score` (or all three, in that order, for a hybrid query with
`"return_score": "all"`). A computed column is an expression, or the exact name of a
column to give it another one, and may use what the search adds. With only `compute` wanted, pass `"select": []`.

## Expressions

`filter` and `compute` take the SQL that LanceDB 0.42 takes, and give the same results:

- `+ - * / %`, `<< >>`, `||`, comparisons between any two values, `AND`, `OR`, `NOT`, `[NOT] IN`,
  `[NOT] BETWEEN`, `[NOT] LIKE`, `[NOT] ILIKE`, `IS [NOT] NULL`, `IS [NOT] TRUE`, `IS [NOT] DISTINCT FROM`, and
  `~`, `~*`, `!~`, `!~*` for regular expressions. Whole numbers wrap around, and dividing them by zero fails.
- `CAST(x AS type)`, `TRY_CAST` and `x::type`, to `boolean`, `tinyint`, `smallint`, `int`, `bigint` (with
  optional `UNSIGNED`), `float`, `double`, `string`, `binary`, `varbinary`, `decimal(p, s)`, `date` or `timestamp`.
- Hex byte literals `X'...'` / `x'...'` for `Binary` and `FixedSizeBinary`, and exact comparisons on `UInt64`,
  `Decimal128`/`Decimal256`, `Binary`, and `FixedSizeBinary` columns (`=`, `!=`, `<`, `<=`, `>`, `>=`, `IN`,
  `BETWEEN`, `IS [NOT] DISTINCT FROM`).
- `date '2024-01-31'` and `timestamp '2024-01-31 10:20:30'`, which may end in `Z` or an offset like `+01:00`. Without
  one it is the time in the column's own zone; if that has a name other than UTC, such as `Europe/Paris`, write the
  offset, because the rules of time zones are not built in. A text without the word in front does not compare with
  a date. Dates less dates give days, and timestamps less timestamps a duration.
- `to_date`, `to_timestamp`, `to_timestamp_seconds`, `_millis`, `_micros` and `_nanos`, `from_unixtime`, `to_unixtime`,
  `date_part` and `date_trunc`.
- On lists and maps: `array_has`, `array_has_any`, `array_has_all`, `array_length`, `empty`, `array_element`,
  `array_position`, `array_to_string`, `l[1]` for an item, counted from 1 or, if negative, from the end,
  `['a', 'b']` or `make_array` for a new list, and `element_at(m, key)` returning `List<value_type>` of entries
  whose key equals `key`.
  Of a list of lists, structs or bytes only the length can be asked. The first three use an index when they look for
  the same in every row of a list column, unless its items are fractions.
- `lower`, `upper`, `length`, `octet_length`, `btrim`, `trim`, `ltrim`, `rtrim`, `substr`, `left`, `right`,
  `replace`, `starts_with`, `ends_with`, `contains`, `strpos`, `concat`, `concat_ws`, `split_part`, `coalesce`,
  `nvl`, `nullif`, `nvl2`, `greatest`, `least`, `abs`, `ceil`, `floor`, `round`, `trunc`, `sqrt`, `signum`,
  `isnan`, `iszero`, `nanvl`, `pi`, `initcap`, `lpad`, `rpad`, `repeat`, `reverse`, `translate`, `ascii`, `chr`,
  `to_hex`, `levenshtein`, `find_in_set`, `substr_index`, `bit_length`, `factorial`, `gcd`, `lcm`, powers,
  logarithms and trigonometry.
- `regexp_like`, `regexp_match`, `regexp_replace`, `regexp_count` and `regexp_instr`.

Text takes single quotes and names that are not plain words take backticks. Double quotes hold a column name in
`filter` and text in `compute`, as in LanceDB. `CASE` is not supported.

An expression that fails for a row, as a division or modulo by zero does, fails with `1` only when evaluated on
rows that are not deleted and that the other conditions joined by `AND` keep (so constant `1 / 0` is deferred
until evaluation runs on at least one row).
