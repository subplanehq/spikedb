# wiki-100k: 98,999 rows, 768 dimensions

2026-12-25, Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Linux x86_64, Python 3.13.18, commit 6a897f0. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.11 | 0.23 | 0.957 | 0.26 | 0.88 | 0.973 | 0.69 | 0.86 |
| arterydb-filter 0.0.1 | graph with filter links, int8 | 0.18 | 0.36 | 0.957 | 0.16 | 0.28 | 0.966 | 0.34 | 0.57 |
| lancedb 0.42.1 | IVF-PQ, re-ranked | 9.09 | 10.56 | 0.983 | 9.88 | 11.10 | 0.954 | 13.88 | 15.78 |
| lancedb-hnsw 0.42.1 | IVF-HNSW-SQ, int8 | 2.99 | 3.35 | 0.965 | 5.52 | 6.24 | 0.977 | 8.18 | 10.60 |
| usearch 2.26.6 | HNSW, int8 | 1.50 | 1.90 | 0.917 (short) | n/a | n/a | n/a | n/a | n/a |
| qdrant-edge 0.10.0 | HNSW, int8, re-scored if needed | 0.15 | 0.19 | 0.960 | 0.22 | 0.27 | 0.962 | 1.09 | 1.62 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Without old versions | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb | 2.4 | 7.0 | 13 | 0.54 | 0.17 | 0.12 | 1.56 |
| arterydb-filter | 3.0 | 8.5 | 19 | 0.55 | 0.18 | 0.12 | 1.63 |
| lancedb | 5.9 | 28.2 | 72 | 0.76 | 0.76 | 0.12 | 1.59 |
| lancedb-hnsw | 5.8 | 132.4 | 28 | 0.92 | 0.92 | 0.20 | 2.66 |
| usearch | 16.9 | 26.8 | 10 | 0.09 | 0.09 | 0.10 | 1.31 |
| qdrant-edge | 2075.8 | 2076.3 | 18 | 0.89 | 0.89 | 1.90 | 24.97 |

## ArteryDB against the README's targets

The targets are for 1,000,000 rows of 768 dimensions. This run is smaller, so a *met* here proves little.

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.11 | met |
| vector p99 | < 1.0 | 0.23 | met |
| hybrid p99 | < 1.0 | 0.86 | met |
| cold open | < 2.0 | 2.39 | **missed** |
| cold first result | < 2.0 | 6.95 | **missed** |
| memory | < 1.2 | 1.56 | **missed** |
