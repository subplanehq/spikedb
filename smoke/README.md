# Smoke tests

What applications do with an embedded vector database, run on LanceDB and on ArteryDB with the same data and the same expectations.

```sh
tools/build.sh
python3 -m pip install lancedb==0.42.1 pylance numpy pandas polars pydantic pytest
python3 -m pytest smoke/            # about 30 seconds
python3 -m pytest smoke/ -rx        # also lists what ArteryDB cannot do yet
```

| File | Use case |
|---|---|
| `test_document_search.py` | Finding the passages that answer a question, and keeping them current |
| `test_agent_memory.py` | A write after every turn, read back at once, many users in one table |
| `test_shop.py` | A catalog under price, stock and category filters, with paging and nightly feeds |
| `test_code_search.py` | Functions by what they do, by name and by file |
| `test_recommendations.py` | Dot product, without what a person has already seen |
| `test_images.py` | Similar pictures, copies, and pictures by caption |
| `test_support_tickets.py` | Queues, similar solved tickets, reports |
| `test_migration.py` | One command from LanceDB, then the same answers |

The text is real: Python's language reference and the source of its standard library. Its embeddings are made from the words, so nothing is downloaded. Pictures, products and factors are generated. Expected rows come from NumPy or plain Python, not from either database.

A test marked `gap` passes on LanceDB and is expected to fail on ArteryDB. When ArteryDB learns the feature the test fails as `XPASS(strict)`: remove the mark. Never mark a bug that loses or damages data; fix it.

The times printed at the end are of small tables and one run. Use [benchmarks](../benchmarks/README.md) to compare speed.
