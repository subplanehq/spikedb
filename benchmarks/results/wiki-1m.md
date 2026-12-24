# wiki-1m: 998,999 rows, 768 dimensions

2026-12-24, Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Linux x86_64, Python 3.13.18, commit 8f89bfe. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.62 | 0.92 | 0.957 | 1.46 | 2.02 | 0.955 | 1.51 | 2.04 |
| lancedb 0.42.1 | IVF-PQ, re-ranked | 11.42 | 13.51 | 0.954 | 24.16 | 26.65 | 0.966 | 28.50 | 52.56 |
| lancedb-hnsw 0.42.1 | IVF-HNSW-SQ, int8 | 3.77 | 4.41 | 0.954 | 22.55 | 36.37 | 0.963 | 29.40 | 56.84 |
| usearch 2.26.6 | HNSW, int8 | 5.73 | 8.71 | 0.904 (short) | n/a | n/a | n/a | n/a | n/a |
| qdrant-edge 0.10.0 | HNSW, int8, re-scored if needed | 0.52 | 0.71 | 0.967 | 1.15 | 1.57 | 0.974 | 3.55 | 6.86 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- |
| arterydb | 2.3 | 15.6 | 144 | 1.56 | 0.95 | 1.24 |
| lancedb | 6.2 | 35.0 | 173 | 7.46 | 0.30 | 0.39 |
| lancedb-hnsw | 6.3 | 1379.0 | 507 | 9.12 | 1.26 | 1.65 |
| usearch | 223.5 | 259.9 | 266 | 0.92 | 0.97 | 1.26 |
| qdrant-edge | 4751.7 | 4753.0 | 298 | 5.85 | 5.82 | 7.59 |

## ArteryDB against the README's targets

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.62 | **missed** |
| vector p99 | < 1.0 | 0.92 | met |
| hybrid p99 | < 1.0 | 2.04 | **missed** |
| cold open | < 2.0 | 2.29 | **missed** |
| cold first result | < 2.0 | 15.57 | **missed** |
| memory | < 1.2 | 1.24 | **missed** |
