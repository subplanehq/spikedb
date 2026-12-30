# Benchmarks

SpikeDB beside [LanceDB](https://github.com/lancedb/lancedb), [USearch](https://github.com/unum-cloud/usearch) and [Qdrant Edge](https://qdrant.tech/edge/), all running inside one Python process on one machine.

```sh
tools/build.sh
python3 -m pip install -r benchmarks/requirements.txt
python3 benchmarks/run.py                    # 99,000 rows, downloads 0.3 GB
python3 benchmarks/run.py --data wiki-1m     # 999,000 rows, the README's target size: downloads 3 GB, needs 20 GB, takes hours
python3 benchmarks/run.py --engines spikedb,lancedb --out benchmarks/results/mine
```

While working on search speed, `--engines spikedb --reuse` builds the index once and then only searches it. Leave `--reuse` out after changing how an index is built or stored.

The chart in the README shows the medians of three rounds of `run.py --reuse`, kept as `results/chart-*.json`. `chart.py` draws it; its first lines say how.

`--out` writes a `.json` with every number and a `.md` with the tables. Published runs are in [results](results).

## The data

Passages of English Wikipedia with their 768-dimensional Cohere embeddings, from the archives of Qdrant's [vector-db-benchmark](https://github.com/qdrant/vector-db-benchmark), checked by hash. 1,000 passages are held out as queries: the vector is the passage's own, and the text is its article's title. Each row also gets one of ten random tags to filter on. `--data synthetic` generates rows of any size without a download.

## What is measured

- **Vector**: nearest 10 rows. **Filtered**: the same among the tenth of the rows with one tag. **Hybrid**: the same filter, with a BM25 query on the title, fused by reciprocal rank. Every engine merges the best 64 rows of each ranking.
- **Latency** is the time of one call from Python, one query at a time, including turning the result into a list of ids. There are 1,000 different queries, asked 5 times over, and each counts with its median, so the p99 is about slow queries and not about a busy machine.
- **Recall** is the share of the exact 10 nearest rows, found by brute force, that the engine returned. Each engine starts at its cheapest setting and moves up until it reaches 95%, and its latency is reported there, so no engine looks fast by being wrong. Hybrid rankings have no exact answer, so hybrid search runs at the setting filtered search needed.
- **Open and first result** starts with the index files dropped from the page cache and Python's imports done, in a new process. Median of 5.
- **Disk** is measured right after the build, and again after `cleanup_old_versions`: SpikeDB keeps the rows as they were before the first `optimize` as an earlier version, for a week.
- **Resident** is the growth of the process's memory from before opening the index, with the engine's code already imported, to after the last query. It counts mapped file pages that were touched, which the system can take back.
- **Disk** is measured after the build has finished and both SpikeDB and LanceDB have removed the versions of the bulk load before the final one (`cleanup_older_than=0`). SpikeDB also builds with its background optimizer off, so a bulk load is one build.

## The rematch

`run.py` stops at the first setting over 95% recall, which compares engines at unequal recall, and one engine at a time, on machines whose speed drifts. `rematch.py` settles small differences between SpikeDB and Qdrant Edge:

- It finds the cheapest setting of each engine that reaches 95, 97, 98 and 99% recall, then lets the engines take turns, one pass over the 1,000 queries each, seven or more times.
- It has eight kinds of filter, from 1 row in 2 to 1 in 1,000, a range, two at once, and labels that follow the subject of the text, with a query about that subject or about another.
- Hybrid search is compared with the exact answer: the exact nearest rows fused with the engine's own text ranking.
- It measures searches per second with several threads and processes, and the speed of adding rows.

Its first lines list the commands. [Results](results/rematch.md).

## What to keep in mind

- One data set is one data set. Compare engines within a run, and try your own rows before choosing.
- SpikeDB is measured twice: as it comes, and with `filter_column="tag"`, which trades memory for faster filtered search. Qdrant Edge does the same for a column with a payload index, which its adapter creates.
- LanceDB is measured twice: with IVF-PQ, its default, and with IVF-HNSW-SQ, the closest to SpikeDB's index. USearch holds only vectors, so it has no filtered or hybrid numbers.
- LanceDB and Qdrant Edge may use several threads for one query. Nothing pins them to one.
- A shared or virtual machine makes p99 noisy. Run twice before believing a small difference.
