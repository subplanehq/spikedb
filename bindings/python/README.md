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

This writes a `<name>.artery` beside each `<name>.lance`, keeps the metric of each vector index, and compares the copied values with the originals. The LanceDB files are not touched. Then change the import. From a checkout, the command is `tools/migrate ./my_local_db`.

`--encoding i8` stores vectors in a quarter of the space at some cost in recall, and `--to DIR` writes elsewhere. `arterydb-migrate --help` lists the rest.

## What is the same

`connect`, `create_table`, `open_table`, `drop_table`, `table_names`, `add`, `delete`, `count_rows`, `search`, `create_index`, `create_fts_index`, `optimize`, `to_arrow` and `to_pandas`. On a search: `where`, `limit`, `offset`, `select`, `metric`, `ef`, `with_row_id`, `rerank`, and `to_list`, `to_arrow`, `to_pandas`, `to_polars` and `to_pydantic`. `tests/test_lancedb_parity.py` runs the same tests against both packages.

## What is different

- Columns hold booleans, integers, floats, strings and vectors. Integers are stored as 64-bit and floats as 64-bit. Timestamps, binary, lists and structs are refused by name.
- There are no embedding functions: pass vectors, not strings, to a vector or hybrid search.
- Every string column has a text index, so `create_fts_index` only indexes the newest rows.
- Rows added since the last `optimize()` are found by scanning, so call it after a large `add`.
- `create_index(filter_column="tag")` makes vector searches that filter on `tag = '...'` faster, for about 60 bytes a row and a slower `optimize`. It is off by default.
- `nprobes`, `refine_factor`, `num_partitions` and `num_sub_vectors` are accepted and do nothing. They tune index types ArteryDB does not have; `ef` is the setting that trades speed for recall.
- Filters always run before ranking.
- Not here yet: `update`, `merge_insert`, versions and `checkout`, schema changes, the async API, and remote databases.
- `add(mode="overwrite")` and `create_table(mode="overwrite")` drop the old table and then write the new one. A crash in between loses the old rows.
