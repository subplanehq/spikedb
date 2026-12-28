# wiki-100k: 98,999 rows, 768 dimensions

2026-12-25, Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Linux x86_64, Python 3.13.18, commit 2fbf5d9. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.09 | 0.14 | 0.971 | 0.25 | 0.76 | 0.982 | 0.60 | 0.78 |
| arterydb-filter 0.0.1 | graph with filter links, int8 | 0.10 | 0.17 | 0.971 | 0.13 | 0.21 | 0.966 | 0.30 | 0.54 |
| lancedb 0.42.1 | IVF-PQ, re-ranked | 9.62 | 11.20 | 0.988 | 10.82 | 12.22 | 0.956 | 15.81 | 17.86 |
| lancedb-hnsw 0.42.1 | IVF-HNSW-SQ, int8 | 2.87 | 3.34 | 0.965 | 5.87 | 6.69 | 0.978 | 8.62 | 10.94 |
| usearch 2.26.6 | HNSW, int8 | 1.63 | 2.03 | 0.918 (short) | n/a | n/a | n/a | n/a | n/a |
| qdrant-edge 0.10.0 | HNSW, int8, re-scored if needed | 0.16 | 0.20 | 0.961 | 0.24 | 0.35 | 0.959 | 1.25 | 1.83 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Without old versions | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb | 2.3 | 7.8 | 20 | 0.54 | 0.17 | 0.12 | 1.57 |
| arterydb-filter | 3.2 | 9.6 | 25 | 0.55 | 0.18 | 0.12 | 1.63 |
| lancedb | 5.8 | 28.0 | 66 | 0.76 | 0.76 | 0.13 | 1.65 |
| lancedb-hnsw | 6.2 | 130.3 | 28 | 0.92 | 0.92 | 0.20 | 2.65 |
| usearch | 15.5 | 25.4 | 9 | 0.09 | 0.09 | 0.10 | 1.31 |
| qdrant-edge | 2280.4 | 2281.5 | 21 | 0.89 | 0.89 | 1.90 | 24.98 |

## ArteryDB against the README's targets

The targets are for 1,000,000 rows of 768 dimensions. This run is smaller, so a *met* here proves little.

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.09 | met |
| vector p99 | < 1.0 | 0.14 | met |
| hybrid p99 | < 1.0 | 0.78 | met |
| cold open | < 2.0 | 2.30 | **missed** |
| cold first result | < 2.0 | 7.83 | **missed** |
| memory | < 1.2 | 1.57 | **missed** |

## On an Apple M1 Pro

2026-12-26, arm, 10 cores, Darwin arm64, Python 3.12.10, commit 65f2d6c. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.07 | 0.10 | 0.971 | 0.17 | 0.54 | 0.982 | 0.37 | 0.46 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- |
| arterydb | 4.7 | 5.4 | 13 | 0.17 | 0.11 | 1.50 |

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.07 | met |
| vector p99 | < 1.0 | 0.10 | met |
| hybrid p99 | < 1.0 | 0.46 | met |
| cold open | < 2.0 | 4.71 | **missed** |
| cold first result | < 2.0 | 5.38 | **missed** |
| memory | < 1.2 | 1.50 | **missed** |

### Notes on the M1 run

**Disk size.** `benchmarks/engines.py` now builds a bulk-loaded table with `auto_optimize=False` and
cleans up the build's old versions (`cleanup_older_than=timedelta(0)`). Before that change, ArteryDB's
default 7-day version history kept every version from the build: `wal-1.log` (351 MB), `wal-2.log`
(279 MB), the intermediate auto-optimized `seg-0.art` (35 MiB) and the final `seg-1.art` (164 MiB),
so `wiki-100k` measured 0.87 GB (868.7 MB) instead of 0.16 GB. After cleanup the table is 0.17 GB
(171.7 MB): one 171.7 MB segment (76.0 MB int8 vectors, 61.9 MB text column, 12.8 MB turned codes,
9.8 MB text indexes, 7.0 MB graph, 1.7 MB filter indexes, 1.6 MB id/tag columns, 0.8 MB vector side
data), a 259-byte manifest and a 40-byte log. The engine's default 7-day version retention is
unchanged; only the benchmark bulk load opts out and cleans the build versions.

LanceDB on the same data and machine with the same `optimize(cleanup_older_than=timedelta(0))`
builds to 387.4 MB (0.39 GB), so ArteryDB is 2.26x smaller on disk under the same cleanup rule.

**Resident memory.** The 0.11 GB resident growth (1.50x raw int8 = 76.0 MB) is mapped file pages
touched by searches, not leaked heap: `vmmap` shows the process's physical footprint stays around 33 MB
while 90-95 MB of the segment's mapped pages are resident. The touched pages are the int8 vectors
(76.0 MB, 1.00x raw), turned vector codes (12.8 MB, 0.17x), graph (7.0 MB, 0.09x), text
postings/terms/norms (9.8 MB, 0.13x) and id/tag columns and indexes (~1.7 MB). On 100k rows each
query's exact rescoring of graph finalists reads random vector rows, so 1,000 diverse queries fault
in essentially the whole vectors section; the ratio is lower at 1M rows.

**Hybrid latency.** The vector and BM25 sides of a hybrid query now search on two threads from
32,000 rows (was 400,000). On `wiki-100k` (98,999 rows) hybrid p50/p99 fell from 0.45/0.62 ms to
0.37/0.46 ms on this machine; with `BLOOD_THREADS=4` a check of the same 1,000 hybrid queries fell
from 0.42/0.63 ms to 0.35/0.50 ms. Recall is unchanged (vector 0.971, filtered 0.982).

**Cold start.** Python now preloads both native library handles when `arterydb` is imported (imports
are outside the benchmark's start timer). Cold open fell from 5.7 ms to 4.7 ms and open + first
result from 6.7 ms to 5.4 ms on this machine. The rest of cold open on macOS is the first table
mapping and page faults; `os.posix_fadvise` is unavailable there, so `_evict` does not drop the
files from the page cache.

**Synthetic 1M check.** On the same machine, `--data synthetic --rows 1000000 --dim 768` (not
`wiki-1m`) gave vector p50/p99 0.09/0.13 ms (recall 0.981), filtered p50/p99 0.32/0.49 ms (recall
0.982), hybrid p50/p99 0.53/1.23 ms, disk 1.21 GB, and resident 1.01 GB (1.32x raw int8). `wiki-1m`
was not fetched: its 3.075 GB archive downloaded at 3.7 MB/s, about 14 minutes before extraction,
data preparation or indexing.

**Hardware.** Apple M1 Pro, 10 cores, 16 GB, macOS Darwin 25.3.0 arm64, Python 3.12.10, Homebrew
clang 23.1.6, run on 2026-12-26. These absolute numbers are not directly comparable to the
2026-12-24 Linux Xeon 4-core run.
