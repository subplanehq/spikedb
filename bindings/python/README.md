# SpikeDB for Python

Vector, full-text and hybrid search inside your process, with the LanceDB API.

```python
import spikedb as lancedb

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
tools/build.sh
python3 -m pip install -e 'bindings/python[migrate]'
spikedb-migrate ./my_local_db
```

This writes a `<name>.artery` beside each `<name>.lance`, keeps the metric of each vector index and the settings of each text index, and compares the copied values with the originals. The LanceDB files are not touched. Then change the import. `tools/migrate ./my_local_db` does the same without installing. The package is not on PyPI yet, so install it from a checkout.

`--encoding i8` stores vectors in a quarter of the space at some cost in recall, and `--to DIR` writes elsewhere. `spikedb-migrate --help` lists the rest.

## Connections

`connect(path, *, auto_optimize=True, storage_options=None, verify_on_open=False)` and `connect_async`
open a local directory, a `file://` URI or an `s3://bucket/prefix` database. For S3, `storage_options`
takes credentials, endpoint, `allow_http`, `cache_dir` and the other keys in `docs/abi.md`. S3 writes
from several processes are linearizable through a conditional lease and ETag-guarded head updates;
immutable files are cached locally and mapped. `verify_on_open=True` checks every segment section
checksum while opening each table; by default opening checks only the log, manifest and segment headers,
and `table.verify()` checks a table later, spreading section checks over the cores where there are
several. `auto_optimize=False` leaves background optimizing to you.

## What is the same

- **Tables:** `connect`, `create_table`, `open_table`, `drop_table`, `table_names`, `add`, `update`, `merge_insert`, `delete`, `add_columns`, `alter_columns`, `drop_columns`, `count_rows`, `optimize`, `verify`, `version`, `checkout`, `checkout_latest`, `restore`, `list_versions`, `tags`, `cleanup_old_versions`, `to_arrow` and `to_pandas`, with `on_bad_vectors` where rows come in.
- **Branches:** `table.branches` has `list`, `create`, `checkout`, `delete`, `diff` and `cherry_pick`, and `current_branch()` names the branch. Branches are copy-on-write forks sharing segments; they can fork from main or another branch, a version or a tag, and a pinned `checkout(name, version)` is read-only.
- **Indexes:** `create_index` in its older and its newer (`config=`) form, `create_scalar_index`, `create_fts_index`, `list_indices` and `index_stats`.
- **Searches:** `search` with one vector, several vectors, text or an embedding string, then `where` (prefilter by default, `prefilter=False` for postfilter), `limit`, `offset`, `order_by`, `select`, `metric`, `distance_range`, `ef`, `with_row_id`, `rerank` (built-in or custom rerankers, `return_score="all"`), and `to_list`, `to_arrow`, `to_batches`, `to_pandas`, `to_polars` or `to_pydantic`.
- **Text queries:** `spikedb.query` has `MatchQuery`, `PhraseQuery`, `BoostQuery`, `MultiMatchQuery`, `CombinedFieldsQuery` and `BooleanQuery`.
- **Models and embeddings:** `spikedb.pydantic` has `LanceModel` and `Vector`; `spikedb.embeddings` has the registry, `TextEmbeddingFunction`, `SourceField`/`VectorField` and lazy `openai`, `sentence-transformers`, `ollama` and `huggingface` adapters. Configs persist in table metadata, missing or all-null vectors are embedded on write, and string searches embed the query for `auto`, `vector` or `hybrid` (not `fts`). `table.embedding_functions` lists the configs.
- **Async:** `connect_async`, and tables with `query()`, `vector_search()` and `search()`, plus async `tags`, `branches`, `index_stats`, `embedding_functions`, `verify` and `optimize`. Each call runs in a worker thread.
- **Threads and processes:** several can use one table at the same time, and searches go on during `optimize`. Threads past the number of cores take turns, so they add little speed and cost little. A list of vectors in one `search` is spread over the cores by itself. On Windows, one process has a table open at a time and its calls take turns.

`tests/test_lancedb_parity.py` runs the same tests against both packages.

## What is different

- Columns keep their Arrow types, with a few exceptions: vectors are `float32`, or `uint8` for vectors of bytes; the large and view layouts of strings, bytes and lists become the plain ones; dictionaries become their values; decimals narrower than 128 bits become `Decimal128`; and a fixed-size list of numbers that is not a vector stores `float32` items. `UInt64` stays unsigned, `Map` keeps its entries and `keys_sorted`, and unions are refused by name.
- Filters and `select` take the functions listed under "Expressions" in `docs/abi.md`. A timestamp column in a named time zone other than UTC only compares with a `timestamp` that gives its offset, such as `timestamp '2024-01-31T10:00:00+01:00'`. Filters compare numbers (including `UInt64` and exact 128/256-bit decimals), text, binary bytes (including `X'...'` hex literals), booleans, dates and times, and look into lists and maps (`element_at`); on other columns, such as vectors, they can only ask `IS NULL`.
- Vectors of bytes (`uint8`) are compared by `hamming` distance only, as in LanceDB, which also makes one of a list of whole numbers from 0 to 255 in a column named like a vector. A query of such a column must hold whole numbers from 0 to 255; LanceDB drops fractions.
- `update(values_sql={"n": "1 / 0"})` is an error even if no row matches; LanceDB only fails when it computes a row.
- `alter_columns` cannot change a list's items across kinds (whole numbers to fractions or back), or a time to or from a named time zone other than UTC. `add_columns` takes no Python functions, and refuses names that searches use, such as `_distance`.
- The embedding adapters import their SDK only when used, cover text only, and do not retry; `max_retries` does nothing. Other providers can be added by registering a `TextEmbeddingFunction`.
- Every column but `UInt64`, bytes, fixed-size binary, decimals, nulls, structs and maps is indexed. In lists of texts, whole numbers, dates or times that is for `array_has`, `array_has_any` and `array_has_all`; other lists are read for every filter. So `create_scalar_index` only indexes the newest rows, and `list_indices` lists every such column. A table made by a version without the index for lists gets it from `create_index()`. `index_stats` accepts a column name or `<column>_idx` and returns `IndexStatistics` (`num_indexed_rows`, `num_unindexed_rows`, `index_type`, `distance_type`, `num_indices`) or `None`; `list_indices` carries the same counts.
- Text search works before `create_fts_index`, in every string column. After it, only the columns you called it for are searched unless `fts_columns` names another.
- `create_fts_index` has all 18 of LanceDB's languages, and its tokenizers `simple`, `whitespace`, `raw`, `ngram`, `code`, `icu` and `icu/split`. Asking for another, such as `jieba/default`, warns. `custom_stop_words` and `with_position` do what they do there. It takes several columns at once, and calling it again replaces the settings without `replace=True`.
- `spikedb.query` has `MatchQuery`, `PhraseQuery`, `BoostQuery`, `MultiMatchQuery`, `CombinedFieldsQuery` and `BooleanQuery`, with the results and scores of LanceDB 0.42.1. That includes what its documentation does not say: `fuzziness=None` allows no differences, and with any other number the words of the query are not turned into stems. A phrase that names no column searches all indexed ones, where LanceDB fails, and `fts_columns` also holds for the parts of such a query that name no column. `CombinedFieldsQuery` requires finite boosts of at least 1, and all listed columns must share the same tokenizer rules.
- `spikedb.rerankers` has `RRFReranker` and `LinearCombinationReranker`, and `Reranker` subclasses can implement `rerank_hybrid`, `rerank_vector` or `rerank_fts`; they return `pyarrow.Table`s with `_relevance_score`. `RRFReranker` and `LinearCombinationReranker(fill=1.0)` run in the library, other rerankers run in Python. With `return_score="all"` results keep `_rowid`, nullable `_distance` and `_score`, and `_relevance_score`. Reranking a vector search needs `query_string` when the query is not text.
- In English, accents are removed before stemming, so "resume" also finds "résumé", which it does not in LanceDB.
- Accents and vowel signs written as characters of their own belong to the word they are in, which matters most in Tamil and Hindi: LanceDB splits words there. Chinese characters and hiragana are a word each, unless you choose `icu`, which knows the words of Chinese, Japanese, Thai, Lao, Khmer and Burmese.
- A table made before manifest version 6 leaves out the word "won", by mistake, until you call `create_fts_index`.
- A table made by a version of SpikeDB without these rules keeps matching exact words until you call `create_fts_index`.
- Tables run `optimize()` by themselves, in the background on one core, once 10,000 new or deleted rows wait for it. `connect(path, auto_optimize=False)` leaves it to you. Until it is done new rows are found by scanning, so call `optimize()` after a large `add` if you want fast searches right away: it uses every core. It makes a new version and can change `_rowid`s, so do not keep those. On Windows it does not run by itself.
- `create_index(filter_column="tag")` makes vector searches that filter on `tag = '...'` faster, for about 60 bytes a row and a slower `optimize`. It is off by default.
- `nprobes`, `refine_factor`, `fast_search` and `bypass_vector_index` are accepted and do nothing, as are the settings of LanceDB's index types, such as `num_partitions`. SpikeDB does not have those index types; `ef` is the setting that trades speed for recall.
- Filters run before ranking; `where(..., prefilter=False)` applies them after ranking.
- Not here yet: URI schemes other than `file://` and `s3://`, union columns, and `add(mode="overwrite")` on a branch. `optimize`'s `delete_unverified` and `retrain`, and `cleanup_old_versions(delete_unverified=...)`, do nothing.
- With a filter that few rows pass, a search of a large table begins with the rows that lie near the query and stops when going on brings little, later the higher `ef` is. Builds before 25 December 2026 scored every row that passed, so at the same `ef` such a search is now faster but can find a little less: at 1 row in 100 of a million, 98% of the nearest at `ef(64)` instead of 99%, and 99% again at `ef(256)`.
- `i8` vectors, for all their speed, limit how many of the true nearest a search can find, to 99.4% on 3 million Cohere passages, and a search gets near that only slowly. To find 99% or more, store the column as `f16`: twice the space, and 99.2% at `ef(384)` on a million of them.
- Old versions stay for 7 days, as in LanceDB, and take space until `optimize()` finds them older than that. To keep them longer, tag them or use `auto_optimize=False`. Opening and reading a table removes none. To free the space of deleted rows now, call `optimize(cleanup_older_than=timedelta(0))`. Tagged versions stay.
- A delete that matches nothing makes no version. Writes between two calls of `optimize` are cleaned up together, once the last is old enough. `list_versions` has no metadata.
- A table keeps showing the newest version after someone else overwrites it; in LanceDB it needs `checkout_latest()`.
- `add(mode="overwrite")` and `create_table(mode="overwrite")` replace the table in one step: a crash leaves the old one or the new one. Until it is done the disk holds both.
- Searches do not check the rows and indexes they read, so after damage on disk they can return wrong rows without an error. `table.verify()` reads the whole table and raises `CorruptError` if anything is damaged; `connect(..., verify_on_open=True)` runs the same check while opening each table, failing immediately. A damaged index is repaired by `create_index()`; damaged rows have to come from a copy.
- When the disk is completely full, `delete`, `optimize` and `cleanup_old_versions` fail too, because all of them write before they free anything. Cleaning up needs only a few KB.
