# C ABI, version 1

The contract `artery.capi` exports and every binding calls. Only `artery_abi_version` is built.
`tools/build.sh` writes the real header to `target/artery.h`.

- Functions return `0` or an `artery.core.Error` code (`Error.code`), and never unwind. `100` means a
  bad handle. A library trap returns 0 with outputs untouched, so callers that get `0` with a zero
  handle or length check `blood_last_trap_code()`.
- Strings are UTF-8 pointer and length. Handles are nonzero `uint64_t`.
- Rows cross as Arrow IPC streams, in both directions, which Python, Node and browsers all read
  without extra code. The library copies incoming rows; results are read in place until freed.
- One handle must not be used from two threads at once.

```c
uint32_t artery_abi_version(void);

/* The last failure on this thread. Returns the full length, writing at most cap bytes. */
size_t  artery_last_error(uint8_t *out, size_t cap);

int32_t artery_connect(const uint8_t *path, size_t path_len, uint64_t *db);
int32_t artery_disconnect(uint64_t db);
int32_t artery_table_names(uint64_t db, uint64_t *result);            /* JSON array */
int32_t artery_create_table(uint64_t db, const uint8_t *name, size_t name_len,
                            const uint8_t *arrow, size_t arrow_len, uint64_t *table);
int32_t artery_open_table(uint64_t db, const uint8_t *name, size_t name_len, uint64_t *table);
int32_t artery_drop_table(uint64_t db, const uint8_t *name, size_t name_len);

int32_t artery_table_close(uint64_t table);
int32_t artery_table_schema(uint64_t table, uint64_t *result);        /* Arrow, no batches */
int32_t artery_table_add(uint64_t table, const uint8_t *arrow, size_t arrow_len);
int32_t artery_table_delete(uint64_t table, const uint8_t *where, size_t where_len, uint64_t *deleted);
int32_t artery_table_count(uint64_t table, const uint8_t *where, size_t where_len, uint64_t *rows);
int32_t artery_table_optimize(uint64_t table);
int32_t artery_table_search(uint64_t table, const uint8_t *query, size_t query_len,
                            uint64_t *result);                        /* Arrow */

const uint8_t *artery_result_data(uint64_t result, size_t *len);
int32_t artery_result_free(uint64_t result);
```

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
  "select": ["id", "text"]
}
```

`metric` is `l2`, `cosine` or `dot`. `fusion` is `{"rrf": {"k": 60}}` or `{"linear": {"weight": 0.7}}`.
Results carry the selected columns, then `_rowid`, then `_distance`, `_score` or `_relevance_score`.
