# wiki-100k: 98,999 rows, 768 dimensions

2026-12-24, Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Linux x86_64, Python 3.13.18, commit 0f9add0. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.35 | 0.51 | 0.959 | 0.83 | 0.95 | 0.957 | 0.89 | 1.38 |
| lancedb 0.42.1 | IVF-PQ, re-ranked | 10.78 | 12.33 | 0.986 | 12.18 | 13.49 | 0.951 | 14.69 | 16.27 |
| lancedb-hnsw 0.42.1 | IVF-HNSW-SQ, int8 | 3.65 | 4.26 | 0.966 | 6.58 | 7.55 | 0.978 | 9.45 | 11.59 |
| usearch 2.26.6 | HNSW, int8 | 3.74 | 4.93 | 0.918 (short) | n/a | n/a | n/a | n/a | n/a |
| qdrant-edge 0.10.0 | HNSW, int8, re-scored if needed | 0.23 | 0.35 | 0.963 | 0.38 | 0.58 | 0.962 | 0.80 | 1.17 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- |
| arterydb | 2.4 | 35.4 | 192 | 0.17 | 0.13 | 1.76 |
| lancedb | 7.0 | 33.7 | 58 | 0.76 | 0.26 | 3.38 |
| lancedb-hnsw | 7.1 | 153.6 | 36 | 0.92 | 0.33 | 4.31 |
| usearch | 19.4 | 33.3 | 13 | 0.09 | 0.11 | 1.40 |
| qdrant-edge | 2360.5 | 2361.8 | 22 | 0.89 | 1.90 | 25.02 |

## ArteryDB against the README's targets

The targets are for 1,000,000 rows of 768 dimensions. This run is smaller, so a *met* here proves little.

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.35 | met |
| vector p99 | < 1.0 | 0.51 | met |
| hybrid p99 | < 1.0 | 1.38 | **missed** |
| cold open | < 2.0 | 2.39 | **missed** |
| cold first result | < 2.0 | 35.43 | **missed** |
| memory | < 1.2 | 1.76 | **missed** |
