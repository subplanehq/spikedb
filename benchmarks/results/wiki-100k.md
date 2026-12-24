# wiki-100k: 98,999 rows, 768 dimensions

2026-12-24, Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Linux x86_64, Python 3.13.18, commit 1631a06. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.17 | 0.29 | 0.953 | 0.39 | 0.52 | 0.958 | 0.74 | 0.93 |
| lancedb 0.42.1 | IVF-PQ, re-ranked | 11.20 | 13.80 | 0.986 | 13.10 | 15.15 | 0.953 | 18.49 | 22.04 |
| lancedb-hnsw 0.42.1 | IVF-HNSW-SQ, int8 | 3.74 | 4.54 | 0.966 | 7.25 | 8.82 | 0.978 | 11.26 | 13.77 |
| usearch 2.26.6 | HNSW, int8 | 3.93 | 5.32 | 0.918 (short) | n/a | n/a | n/a | n/a | n/a |
| qdrant-edge 0.10.0 | HNSW, int8, re-scored if needed | 0.23 | 0.38 | 0.960 | 0.35 | 0.57 | 0.963 | 1.62 | 2.29 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- |
| arterydb | 3.2 | 12.4 | 12 | 0.16 | 0.10 | 1.38 |
| lancedb | 7.4 | 33.8 | 58 | 0.76 | 0.12 | 1.60 |
| lancedb-hnsw | 7.6 | 150.9 | 31 | 0.92 | 0.20 | 2.65 |
| usearch | 24.6 | 46.5 | 14 | 0.09 | 0.10 | 1.31 |
| qdrant-edge | 2305.7 | 2307.5 | 21 | 0.89 | 1.90 | 24.98 |

## ArteryDB against the README's targets

The targets are for 1,000,000 rows of 768 dimensions. This run is smaller, so a *met* here proves little.

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.17 | met |
| vector p99 | < 1.0 | 0.29 | met |
| hybrid p99 | < 1.0 | 0.93 | met |
| cold open | < 2.0 | 3.16 | **missed** |
| cold first result | < 2.0 | 12.42 | **missed** |
| memory | < 1.2 | 1.38 | **missed** |
