# Benchmarks

ArteryDB beside [LanceDB](https://github.com/lancedb/lancedb), [USearch](https://github.com/unum-cloud/usearch) and [Qdrant Edge](https://qdrant.tech/edge/), all running inside one Python process on one machine.

```sh
tools/build.sh
python3 -m pip install -r benchmarks/requirements.txt
python3 benchmarks/run.py                    # 100,000 rows of 768 dimensions
python3 benchmarks/run.py --rows 1000000     # the size the README's targets are about: 5 GB of disk per engine, hours
python3 benchmarks/run.py --engines arterydb,lancedb --out benchmarks/results/mine
```

`--out` writes a `.json` with every number and a `.md` with the tables. Published runs are in [results](results).

## What is measured

- **Vector**: nearest 10 rows. **Filtered**: the same among the tenth of the rows with one tag. **Hybrid**: the same filter, with a three-word BM25 query fused by reciprocal rank.
- **Latency** is the time of one call from Python, one query at a time, including turning the result into a list of ids. 1,000 different queries, after 100 to warm up.
- **Recall** is the share of the exact 10 nearest rows, found by brute force, that the engine returned. Each engine starts at its cheapest setting and moves up until it reaches 95%, and its latency is reported there, so no engine looks fast by being wrong. Hybrid rankings have no exact answer, so hybrid search runs at the setting filtered search needed.
- **Open and first result** starts with the index files dropped from the page cache and Python's imports done, in a new process. Median of 5.
- **Resident** is the growth of the process's memory from before opening the index to after the last query. It counts mapped file pages that were touched, which the system can take back.

## What to keep in mind

- The rows are synthetic, from a fixed seed: clustered vectors lying near a 32-dimensional surface, and words with natural-language frequencies. Recall and latency on your embeddings will differ, so compare engines within a run and not across data sets.
- LanceDB is measured twice: with IVF-PQ, its default, and with IVF-HNSW-SQ, the closest to ArteryDB's index. USearch holds only vectors, so it has no filtered or hybrid numbers.
- LanceDB and Qdrant Edge may use several threads for one query. Nothing pins them to one.
- A shared or virtual machine makes p99 noisy. Run twice before believing a small difference.
