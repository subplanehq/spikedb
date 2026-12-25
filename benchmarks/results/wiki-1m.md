# wiki-1m: 998,999 rows, 768 dimensions

2026-12-25, Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Linux x86_64, Python 3.13.18, commit 6a897f0. 1000 queries, one at a time, top 10. Milliseconds unless noted.

Each engine runs at its cheapest setting that reaches 95% recall; *(short)* marks one that never does.

| Engine | Index | Vector p50 | p99 | Recall | Filtered p50 | p99 | Recall | Hybrid p50 | p99 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb 0.0.1 | graph, int8 | 0.23 | 0.39 | 0.954 | 0.77 | 1.03 | 0.952 | 1.21 | 2.03 |
| arterydb-filter 0.0.1 | graph with filter links, int8 | 0.32 | 0.47 | 0.954 | 0.45 | 0.60 | 0.956 | 0.69 | 2.05 |
| qdrant-edge 0.10.0 | HNSW, int8, re-scored if needed | 0.35 | 0.48 | 0.959 | 0.68 | 0.94 | 0.963 | 2.08 | 5.03 |
| usearch 2.26.6 | HNSW, int8 | 4.45 | 6.74 | 0.904 (short) | n/a | n/a | n/a | n/a | n/a |
| lancedb 0.42.1 | IVF-PQ, re-ranked | 11.23 | 12.93 | 0.956 | 21.90 | 23.99 | 0.965 | 27.96 | 58.92 |
| lancedb-hnsw 0.42.1 | IVF-HNSW-SQ, int8 | 3.54 | 4.05 | 0.959 | 23.30 | 34.96 | 0.965 | 29.32 | 69.20 |

| Engine | Open | Open and first result | Build (s) | Disk (GB) | Without old versions | Resident (GB) | Resident / raw int8 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| arterydb | 3.0 | 12.0 | 141 | 5.34 | 1.69 | 1.05 | 1.37 |
| arterydb-filter | 3.1 | 12.0 | 228 | 5.40 | 1.75 | 1.11 | 1.44 |
| qdrant-edge | 4451.5 | 4455.5 | 287 | 5.85 | 5.85 | 5.82 | 7.59 |
| usearch | 180.8 | 210.6 | 177 | 0.92 | 0.92 | 0.97 | 1.26 |
| lancedb | 7.2 | 39.1 | 161 | 7.46 | 7.46 | 0.30 | 0.39 |
| lancedb-hnsw | 6.0 | 1279.8 | 339 | 9.12 | 9.12 | 1.26 | 1.64 |

## ArteryDB against the README's targets

| Target | Goal | Measured |  |
| --- | --- | --- | --- |
| vector p50 | < 0.5 | 0.23 | met |
| vector p99 | < 1.0 | 0.39 | met |
| hybrid p99 | < 1.0 | 2.03 | **missed** |
| cold open | < 2.0 | 3.03 | **missed** |
| cold first result | < 2.0 | 11.95 | **missed** |
| memory | < 1.2 | 1.37 | **missed** |
