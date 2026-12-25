# ArteryDB for Python

Vector, full-text and hybrid search inside your process, with the LanceDB API.

```python
import arterydb as lancedb

db = lancedb.connect("./my_local_db")
table = db.create_table("documents", data=[
    {"id": 1, "text": "Zero-copy memory mapped HNSW", "vector": [0.12, 0.84], "tag": "systems"},
    {"id": 2, "text": "Deterministic crash recovery", "vector": [0.45, 0.21], "tag": "storage"},
])

results = (
    table.search(query_type="hybrid")
    .vector([0.10, 0.80])
    .text("memory mapped")
    .where("tag = 'systems'")
    .limit(10)
    .to_list()
)
```

## Moving from LanceDB

```sh
pip install 'arterydb[migrate]'
arterydb-migrate ./my_local_db
```

This writes a `<name>.artery` beside each `<name>.lance`, keeps the metric of each vector index and the settings of each text index, and compares the copied values with the originals. The LanceDB files are not touched. Then change the import. From a checkout, the command is `tools/migrate ./my_local_db`.

`--encoding i8` stores vectors in a quarter of the space at some cost in recall, and `--to DIR` writes elsewhere. `arterydb-migrate --help` lists the rest.

## What is the same

- **Tables:** `connect`, `create_table`, `open_table`, `drop_table`, `table_names`, `add`, `update`, `merge_insert`, `delete`, `add_columns`, `alter_columns`, `drop_columns`, `count_rows`, `optimize`, `version`, `checkout`, `checkout_latest`, `restore`, `list_versions`, `tags`, `cleanup_old_versions`, `to_arrow` and `to_pandas`, with `on_bad_vectors` where rows come in.
- **Indexes:** `create_index` in its older and its newer (`config=`) form, `create_scalar_index`, `create_fts_index` and `list_indices`.
- **Searches:** `search` with one vector, several vectors or text, then `where`, `limit`, `offset`, `select`, `metric`, `distance_range`, `ef`, `with_row_id`, `rerank`, and `to_list`, `to_arrow`, `to_batches`, `to_pandas`, `to_polars` or `to_pydantic`.
- **Models:** `arterydb.pydantic` has `LanceModel` and `Vector`.
- **Async:** `connect_async`, and tables with `query()`, `vector_search()` and `search()`. Each call runs in a worker thread.
- **Threads and processes:** several can use one table at the same time, and searches go on during `optimize`. Threads past the number of cores take turns, so they add little speed and cost little. A list of vectors in one `search` is spread over the cores by itself. On Windows, one process has a table open at a time and its calls take turns.

`tests/test_lancedb_parity.py` runs the same tests against both packages.

## What is different

- Columns keep their Arrow types, with four exceptions: vectors are `float32`, or `uint8` for vectors of bytes, unsigned 64-bit integers become signed, the large and view layouts of strings, bytes and lists become the plain ones, and dictionaries become their values. Maps and unions are refused by name.
- Filters and `select` take the functions listed under "Expressions" in `docs/abi.md`. A timestamp column in a named time zone other than UTC only compares with a `timestamp` that gives its offset, such as `timestamp '2024-01-31T10:00:00+01:00'`. On bytes, decimals and vectors filters can only ask `IS NULL`.
- Vectors of bytes (`uint8`) are compared by `hamming` distance only, as in LanceDB, which also makes one of a list of whole numbers from 0 to 255 in a column named like a vector. A query of such a column must hold whole numbers from 0 to 255; LanceDB drops fractions.
- `update(values_sql={"n": "1 / 0"})` is an error even if no row matches; LanceDB only fails when it computes a row.
- `alter_columns` cannot change the precision of a decimal, the items of a list, or a time to or from a named time zone other than UTC. `add_columns` takes no Python functions, and refuses names that searches use, such as `_distance`.
- There are no embedding functions: pass vectors, not strings, to a vector or hybrid search.
- Every column but bytes, decimals and structs is indexed. In lists of texts, whole numbers, dates or times that is for `array_has`, `array_has_any` and `array_has_all`; other lists are read for every filter. So `create_scalar_index` only indexes the newest rows, and `list_indices` lists every such column. A table made by a version without the index for lists gets it from `create_index()`.
- Text search works before `create_fts_index`, in every string column. After it, only the columns you called it for are searched unless `fts_columns` names another.
- `create_fts_index` has all 18 of LanceDB's languages, and its tokenizers `simple`, `whitespace`, `raw`, `ngram`, `code`, `icu` and `icu/split`. Asking for another, such as `jieba/default`, warns. `custom_stop_words` and `with_position` do what they do there. It takes several columns at once, and calling it again replaces the settings without `replace=True`.
- `arterydb.query` has `MatchQuery`, `PhraseQuery`, `BoostQuery`, `MultiMatchQuery` and `BooleanQuery`, with the results and scores of LanceDB 0.42.1. That includes what its documentation does not say: `fuzziness=None` allows no differences, and with any other number the words of the query are not turned into stems. A phrase that names no column searches all indexed ones, where LanceDB fails, and `fts_columns` also holds for the parts of such a query that name no column. There is no `CombinedFieldsQuery`.
- In English, accents are removed before stemming, so "resume" also finds "résumé", which it does not in LanceDB.
- Accents and vowel signs written as characters of their own belong to the word they are in, which matters most in Tamil and Hindi: LanceDB splits words there. Chinese characters and hiragana are a word each, unless you choose `icu`, which knows the words of Chinese, Japanese, Thai, Lao, Khmer and Burmese.
- A table made before manifest version 6 leaves out the word "won", by mistake, until you call `create_fts_index`.
- A table made by a version of ArteryDB without these rules keeps matching exact words until you call `create_fts_index`.
- Tables run `optimize()` by themselves, in the background on one core, once 10,000 new or deleted rows wait for it. `connect(path, auto_optimize=False)` leaves it to you. Until it is done new rows are found by scanning, so call `optimize()` after a large `add` if you want fast searches right away: it uses every core. It makes a new version and can change `_rowid`s, so do not keep those. On Windows it does not run by itself.
- `create_index(filter_column="tag")` makes vector searches that filter on `tag = '...'` faster, for about 60 bytes a row and a slower `optimize`. It is off by default.
- `nprobes`, `refine_factor`, and the settings of LanceDB's index types, such as `num_partitions`, are accepted and do nothing. ArteryDB does not have those index types; `ef` is the setting that trades speed for recall.
- With a filter that few rows pass, a search of a large table begins with the rows that lie near the query and stops when going on brings little, later the higher `ef` is. Builds before 25 December 2026 scored every row that passed, so at the same `ef` such a search is now faster but can find a little less: at 1 row in 100 of a million, 98% of the nearest at `ef(64)` instead of 99%, and 99% again at `ef(256)`.
- `i8` vectors, for all their speed, limit how many of the true nearest a search can find, to 99.4% on 3 million Cohere passages, and a search gets near that only slowly. To find 99% or more, store the column as `f16`: twice the space, and 99.2% at `ef(384)` on a million of them.
- Filters always run before ranking.
- Not here yet: remote databases, branches and `index_stats`.
- Old versions stay for 7 days, as in LanceDB, and take space until `optimize()` finds them older than that. To keep them longer, tag them or use `auto_optimize=False`. Opening and reading a table removes none. To free the space of deleted rows now, call `optimize(cleanup_older_than=timedelta(0))`. Tagged versions stay.
- A delete that matches nothing makes no version. Writes between two calls of `optimize` are cleaned up together, once the last is old enough. `list_versions` has no metadata.
- A table keeps showing the newest version after someone else overwrites it; in LanceDB it needs `checkout_latest()`.
- `add(mode="overwrite")` and `create_table(mode="overwrite")` replace the table in one step: a crash leaves the old one or the new one. Until it is done the disk holds both.
- Searches do not check the rows and indexes they read, so after damage on disk they can return wrong rows without an error. `table.verify()` reads the whole table and raises `CorruptError` if anything is damaged. A damaged index is repaired by `create_index()`; damaged rows have to come from a copy.
- When the disk is completely full, `delete`, `optimize` and `cleanup_old_versions` fail too, because all of them write before they free anything. Cleaning up needs only a few KB.
