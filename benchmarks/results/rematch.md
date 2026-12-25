# The rematch: ArteryDB against Qdrant Edge

2026-12-25, ArteryDB at 2fbf5d9, Qdrant Edge 0.10.0 (the newest on PyPI). Intel Xeon at 2.1 GHz, 4 cores, 15 GB of memory, Linux, Python 3.13. Both engines keep the vectors as int8 and return the top 10. How it is measured: [The rematch](../README.md#the-rematch).

Both engines run in one process and take turns, because this machine's speed drifts by half and more within minutes. Times are comparable within a table, not between tables. Qdrant Edge runs with its 4-bit TurboQuant codes and oversampling 2, which was its fastest setup at a million rows.

**At equal recall ArteryDB is about twice as fast as Qdrant Edge at vector search and two to four times as fast at hybrid search. It loses on a few filters, on the last percent of recall over harder data, and on the memory an index build needs.**

Where ArteryDB wins (median times):

- **Vector search**: 1.9 to 2.4 times as fast at 999,000 rows, from 95 to 99% recall, and 1.9 to 2.2 times at 99,000. At 3,000,000 harder rows, 1.6 to 2.4 times up to 98%.
- **Hybrid search**: 2.2 to 4.6 times at 999,000 rows.
- **Most filters**: 1.6 times and up at 999,000 rows, and more with [`filter_column`](../../bindings/python/README.md) on the filtered column.
- **Threads and processes**: 4 threads do about 10,000 vector searches a second at 999,000 rows, against 2,100. Four processes do 20,000 against 6,400, in a tenth of the memory.
- **Opening a table**: 2.4 ms against 4.5 s at 999,000 rows.
- **Adding rows** in batches, memory while searching (1.0 against 5.8 GB) and disk once old versions are cleaned up (1.7 against 5.8 GB).

Where Qdrant Edge wins or draws:

- **A filter that keeps 1 row in 100, without `filter_column`**: ArteryDB takes 1.4 times as long at 999,000 rows when 95% recall is enough, and 2.8 times as long at 3,000,000. It then always reads every matching row, so it also returns about 99% recall. With `filter_column` it is 2.8 times as fast instead (999,000 rows).
- **99% recall on the 3,000,000 Cohere vectors**: Qdrant Edge gets there in 2.3 ms. ArteryDB does not, up to effort 512.
- **The slowest searches in a few places**: p99 at 95% recall on those 3,000,000 rows (1.00 against 0.83 ms), and at 99,000 rows a 1 in 10 filter (0.70 against 0.30 ms) or labels about another subject (0.88 against 0.73 ms), both without `filter_column`.
- **A filter that keeps 1 row in 1,000**: level at 999,000 rows.
- **Memory while building**: ArteryDB needs 7.4 GB of its own at 999,000 rows, Qdrant Edge 3.4.
- **The first search after adding rows**: 21 to 39 ms against 5 to 12 after adding 10,000 to 20,000 rows. The searches after it are three times as fast as Qdrant Edge's.
- **Adding rows one by one without waiting for the disk**, which ArteryDB does not offer.

## 999,000 passages of Wikipedia, 768 dimensions

Two runs of seven rounds, 1,000 queries each. *Own subject* filters on a label that follows the subject of the query, *other subject* on one that does not.

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.34 / 0.49 (0.958) | 0.16 / 0.22 (0.961) | 2.2 / 2.2 |  |  |
| vector | 0.97 | 0.46 / 0.58 (0.972) | 0.19 / 0.26 (0.973) | 2.4 / 2.2 |  |  |
| vector | 0.98 | 0.55 / 0.67 (0.981) | 0.24 / 0.30 (0.980) | 2.4 / 2.2 |  |  |
| vector | 0.99 | 0.80 / 0.94 (0.990) | 0.41 / 0.51 (0.991) | 1.9 / 1.8 |  |  |
| filtered: 1 in 2 | 0.95 | 1.10 / 1.57 (0.950) | 0.27 / 0.37 (0.967) | 4.1 / 4.2 |  |  |
| filtered: 1 in 2 | 0.97 | 1.60 / 2.10 (0.973) | 0.28 / 0.41 (0.975) | 5.8 / 5.1 |  |  |
| filtered: 1 in 2 | 0.98 | 2.35 / 3.20 (0.984) | 0.33 / 0.45 (0.980) | 7.2 / 7.2 |  |  |
| filtered: 1 in 2 | 0.99 | 4.37 / 5.78 (0.991) | 0.60 / 0.86 (0.991) | 7.2 / 6.7 |  |  |
| filtered: 1 in 10 | 0.95 | 0.76 / 0.95 (0.951) | 0.46 / 0.62 (0.969) | 1.6 / 1.5 | 0.28 / 0.36 (0.951) | 2.7 / 2.6 |
| filtered: 1 in 10 | 0.97 | 1.03 / 1.28 (0.972) | 0.57 / 0.75 (0.979) | 1.8 / 1.7 | 0.40 / 0.50 (0.970) | 2.6 / 2.6 |
| filtered: 1 in 10 | 0.98 | 1.51 / 1.91 (0.983) | 0.67 / 0.92 (0.982) | 2.2 / 2.1 | 0.70 / 0.83 (0.983) | 2.2 / 2.3 |
| filtered: 1 in 10 | 0.99 | 2.65 / 3.37 (0.992) | 1.16 / 1.54 (0.991) | 2.3 / 2.2 | not reached |  |
| filtered: 1 in 100 | 0.95 | 0.58 / 0.73 (0.958) | 0.82 / 0.95 (0.994) | 0.7 / 0.8 | 0.21 / 0.35 (0.955) | 2.8 / 2.1 |
| filtered: 1 in 100 | 0.97 | 0.73 / 0.93 (0.974) | 0.82 / 0.95 (0.994) | 0.9 / 1.0 | 0.25 / 0.33 (0.971) | 2.9 / 2.8 |
| filtered: 1 in 100 | 0.98 | 0.90 / 1.14 (0.982) | 0.82 / 0.95 (0.994) | 1.1 / 1.2 | 0.31 / 0.41 (0.981) | 2.9 / 2.8 |
| filtered: 1 in 100 | 0.99 | 1.26 / 1.58 (0.990) | 0.82 / 0.95 (0.994) | 1.5 / 1.7 | 0.68 / 0.75 (0.990) | 1.9 / 2.1 |
| filtered: 1 in 1,000 | 0.95 | 0.21 / 0.27 (1.000) | 0.21 / 0.24 (0.995) | 1.0 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.21 / 0.27 (1.000) | 0.21 / 0.24 (0.995) | 1.0 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.21 / 0.27 (1.000) | 0.21 / 0.24 (0.995) | 1.0 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.21 / 0.27 (1.000) | 0.21 / 0.24 (0.995) | 1.0 / 1.1 |  |  |
| filtered: own subject | 0.95 | 0.74 / 1.00 (0.955) | 0.33 / 0.52 (0.964) | 2.3 / 1.9 | 0.24 / 0.39 (0.964) | 3.1 / 2.6 |
| filtered: own subject | 0.97 | 1.10 / 1.47 (0.974) | 0.38 / 0.62 (0.975) | 2.9 / 2.4 | 0.30 / 0.48 (0.977) | 3.6 / 3.1 |
| filtered: own subject | 0.98 | 1.43 / 1.90 (0.983) | 0.44 / 0.69 (0.982) | 3.3 / 2.8 | 0.36 / 0.53 (0.982) | 3.9 / 3.6 |
| filtered: own subject | 0.99 | 2.08 / 2.76 (0.990) | 0.61 / 1.03 (0.990) | 3.4 / 2.7 | 0.65 / 0.93 (0.990) | 3.2 / 3.0 |
| filtered: other subject | 0.95 | 4.21 / 5.27 (0.961) | 1.13 / 3.62 (0.955) | 3.7 / 1.5 | 0.71 / 0.96 (0.952) | 5.9 / 5.5 |
| filtered: other subject | 0.97 | 14.30 / 18.45 (0.985) | 1.81 / 3.62 (0.975) | 7.9 / 5.1 | 1.40 / 1.76 (0.971) | 10.2 / 10.5 |
| filtered: other subject | 0.98 | 14.30 / 18.45 (0.985) | 2.36 / 3.15 (0.982) | 6.0 / 5.8 | not reached |  |
| filtered: price below 300 of 1,000 | 0.95 | 1.11 / 1.42 (0.951) | 0.45 / 0.63 (0.965) | 2.5 / 2.2 |  |  |
| filtered: price below 300 of 1,000 | 0.97 | 1.92 / 2.44 (0.976) | 0.50 / 0.69 (0.976) | 3.8 / 3.5 |  |  |
| filtered: price below 300 of 1,000 | 0.98 | 2.63 / 3.37 (0.984) | 0.58 / 0.71 (0.980) | 4.6 / 4.8 |  |  |
| filtered: price below 300 of 1,000 | 0.99 | 10.32 / 15.46 (0.998) | 0.88 / 1.10 (0.990) | 11.7 / 14.0 |  |  |
| filtered: 1 in 10 and price below 300 | 0.95 | 2.57 / 3.04 (0.958) | 0.63 / 0.80 (0.956) | 4.1 / 3.8 |  |  |
| filtered: 1 in 10 and price below 300 | 0.97 | 6.14 / 7.97 (0.976) | 0.83 / 1.05 (0.972) | 7.4 / 7.6 |  |  |
| filtered: 1 in 10 and price below 300 | 0.98 | 15.59 / 19.62 (0.996) | 1.14 / 1.39 (0.981) | 13.7 / 14.1 |  |  |
| filtered: 1 in 10 and price below 300 | 0.99 | 15.59 / 19.62 (0.996) | 1.71 / 1.95 (0.994) | 9.1 / 10.1 |  |  |
| hybrid | 0.95 | 1.35 / 3.65 (0.969) | 0.35 / 1.54 (0.960) | 3.9 / 2.4 |  |  |
| hybrid | 0.97 | not reached | 0.45 / 1.67 (0.973) |  |  |  |
| hybrid: 1 in 10 | 0.95 | 2.23 / 5.05 (0.969) | 1.03 / 1.49 (0.973) | 2.2 / 3.4 | 0.52 / 1.57 (0.951) | 4.3 / 3.2 |
| hybrid: 1 in 10 | 0.97 | 15.98 / 22.71 (0.979) | 1.03 / 1.49 (0.973) | 15.5 / 15.3 | not reached |  |
| hybrid: own subject | 0.95 | 2.30 / 5.71 (0.970) | 0.74 / 1.63 (0.973) | 3.1 / 3.5 | 0.50 / 1.49 (0.966) | 4.6 / 3.8 |
| hybrid: own subject | 0.97 | 2.30 / 5.71 (0.970) | 0.74 / 1.63 (0.973) | 3.1 / 3.5 | 0.58 / 1.58 (0.975) | 4.0 / 3.6 |
| hybrid: own subject | 0.98 | 10.19 / 18.51 (0.980) | not reached |  | not reached |  |

*Not reached* means no setting we tried gets there. Efforts go up in steps, so an engine can land above the goal: Qdrant Edge's 0.996 to 0.998 with two filters or a price range comes from ACORN, the only setting of it that passes 98 or 99% there. Hybrid recall is the overlap with the exact nearest rows fused with the engine's own text ranking.

## 99,000 passages of Wikipedia

Two runs of nine rounds.

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.18 / 0.22 (0.961) | 0.09 / 0.12 (0.971) | 2.1 / 1.9 |  |  |
| vector | 0.97 | 0.19 / 0.24 (0.973) | 0.09 / 0.12 (0.971) | 2.2 / 2.0 |  |  |
| vector | 0.98 | 0.20 / 0.25 (0.981) | 0.10 / 0.13 (0.983) | 2.0 / 2.0 |  |  |
| vector | 0.99 | 0.26 / 0.30 (0.992) | 0.14 / 0.18 (0.991) | 1.9 / 1.7 |  |  |
| filtered: 1 in 2 | 0.95 | 0.28 / 0.37 (0.952) | 0.12 / 0.16 (0.980) | 2.4 / 2.3 |  |  |
| filtered: 1 in 2 | 0.97 | 0.36 / 0.49 (0.973) | 0.12 / 0.16 (0.980) | 3.2 / 3.1 |  |  |
| filtered: 1 in 2 | 0.98 | 0.46 / 0.58 (0.982) | 0.14 / 0.18 (0.988) | 3.3 / 3.2 |  |  |
| filtered: 1 in 2 | 0.99 | 0.59 / 0.72 (0.990) | 0.16 / 0.21 (0.992) | 3.6 / 3.4 |  |  |
| filtered: 1 in 10 | 0.95 | 0.24 / 0.30 (0.968) | 0.22 / 0.70 (0.983) | 1.1 / 0.4 | 0.12 / 0.15 (0.969) | 2.1 / 2.1 |
| filtered: 1 in 10 | 0.97 | 0.27 / 0.32 (0.979) | 0.22 / 0.70 (0.983) | 1.2 / 0.5 | 0.13 / 0.16 (0.979) | 2.0 / 1.9 |
| filtered: 1 in 10 | 0.98 | 0.29 / 0.34 (0.984) | 0.22 / 0.70 (0.983) | 1.3 / 0.5 | 0.14 / 0.18 (0.984) | 2.0 / 2.0 |
| filtered: 1 in 10 | 0.99 | 0.39 / 0.48 (0.991) | 0.30 / 0.38 (0.993) | 1.3 / 1.3 | 0.17 / 0.21 (0.990) | 2.3 / 2.3 |
| filtered: 1 in 100 | 0.95 | 0.19 / 0.23 (1.000) | 0.16 / 0.20 (0.996) | 1.2 / 1.2 | 0.11 / 0.20 (0.967) | 1.7 / 1.1 |
| filtered: 1 in 100 | 0.97 | 0.19 / 0.23 (1.000) | 0.16 / 0.20 (0.996) | 1.2 / 1.2 | 0.14 / 0.19 (0.988) | 1.4 / 1.2 |
| filtered: 1 in 100 | 0.98 | 0.19 / 0.23 (1.000) | 0.16 / 0.20 (0.996) | 1.2 / 1.2 | 0.14 / 0.19 (0.988) | 1.4 / 1.2 |
| filtered: 1 in 100 | 0.99 | 0.19 / 0.23 (1.000) | 0.16 / 0.20 (0.996) | 1.2 / 1.2 | 0.15 / 0.20 (0.996) | 1.3 / 1.1 |
| filtered: 1 in 1,000 | 0.95 | 0.13 / 0.15 (1.000) | 0.08 / 0.10 (0.996) | 1.6 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.13 / 0.15 (1.000) | 0.08 / 0.10 (0.996) | 1.6 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.13 / 0.15 (1.000) | 0.08 / 0.10 (0.996) | 1.6 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.13 / 0.15 (1.000) | 0.08 / 0.10 (0.996) | 1.6 / 1.5 |  |  |
| filtered: own subject | 0.95 | 0.22 / 0.27 (0.955) | 0.15 / 0.25 (0.981) | 1.4 / 1.1 | 0.11 / 0.14 (0.971) | 2.0 / 1.9 |
| filtered: own subject | 0.97 | 0.25 / 0.32 (0.974) | 0.15 / 0.25 (0.981) | 1.7 / 1.2 | 0.11 / 0.14 (0.971) | 2.3 / 2.2 |
| filtered: own subject | 0.98 | 0.29 / 0.38 (0.982) | 0.15 / 0.25 (0.981) | 1.9 / 1.5 | 0.13 / 0.15 (0.984) | 2.3 / 2.5 |
| filtered: own subject | 0.99 | 0.44 / 0.56 (0.992) | 0.22 / 0.35 (0.992) | 2.0 / 1.6 | 0.17 / 0.21 (0.991) | 2.5 / 2.6 |
| filtered: other subject | 0.95 | 0.60 / 0.73 (0.950) | 0.29 / 0.88 (0.959) | 2.1 / 0.8 | 0.18 / 0.36 (0.959) | 3.2 / 2.0 |
| filtered: other subject | 0.97 | 0.81 / 0.98 (0.975) | 0.35 / 1.05 (0.976) | 2.3 / 0.9 | 0.22 / 0.74 (0.972) | 3.7 / 1.3 |
| filtered: other subject | 0.98 | 0.92 / 1.11 (0.981) | 0.40 / 1.02 (0.983) | 2.3 / 1.1 | 0.29 / 0.35 (0.981) | 3.2 / 3.2 |
| filtered: other subject | 0.99 | 1.48 / 1.82 (0.993) | 0.43 / 0.83 (0.990) | 3.5 / 2.2 | 0.48 / 0.57 (0.991) | 3.1 / 3.2 |
| filtered: price below 300 of 1,000 | 0.95 | 0.27 / 0.33 (0.959) | 0.19 / 0.26 (0.982) | 1.5 / 1.3 |  |  |
| filtered: price below 300 of 1,000 | 0.97 | 0.34 / 0.42 (0.975) | 0.19 / 0.26 (0.982) | 1.8 / 1.6 |  |  |
| filtered: price below 300 of 1,000 | 0.98 | 0.39 / 0.48 (0.981) | 0.19 / 0.26 (0.982) | 2.1 / 1.9 |  |  |
| filtered: price below 300 of 1,000 | 0.99 | 0.59 / 0.68 (0.992) | 0.25 / 0.31 (0.991) | 2.4 / 2.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.95 | 0.76 / 0.88 (0.954) | 0.22 / 0.28 (0.995) | 3.5 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.97 | 0.78 / 0.88 (0.970) | 0.22 / 0.28 (0.995) | 3.5 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.98 | 0.78 / 0.89 (0.983) | 0.22 / 0.28 (0.995) | 3.5 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.99 | 0.85 / 1.36 (0.992) | 0.22 / 0.28 (0.995) | 3.9 / 4.9 |  |  |
| hybrid | 0.95 | 0.70 / 0.99 (0.952) | 0.25 / 0.49 (0.980) | 2.8 / 2.0 |  |  |
| hybrid | 0.97 | 0.77 / 1.07 (0.971) | 0.25 / 0.49 (0.980) | 3.1 / 2.2 |  |  |
| hybrid | 0.98 | 1.03 / 1.33 (0.988) | 0.32 / 0.60 (0.985) | 3.2 / 2.2 |  |  |
| hybrid: 1 in 10 | 0.95 | 1.03 / 1.62 (0.958) | 0.61 / 0.84 (0.982) | 1.7 / 1.9 | 0.30 / 0.53 (0.976) | 3.5 / 3.1 |
| hybrid: 1 in 10 | 0.97 | 1.08 / 1.68 (0.971) | 0.61 / 0.84 (0.982) | 1.8 / 2.0 | 0.30 / 0.53 (0.976) | 3.6 / 3.2 |
| hybrid: 1 in 10 | 0.98 | 1.38 / 1.96 (0.987) | 0.61 / 0.84 (0.982) | 2.3 / 2.3 | 0.40 / 0.74 (0.981) | 3.4 / 2.7 |
| hybrid: own subject | 0.95 | 1.03 / 1.65 (0.960) | 0.50 / 0.74 (0.987) | 2.0 / 2.2 | 0.31 / 0.53 (0.986) | 3.3 / 3.1 |
| hybrid: own subject | 0.97 | 1.09 / 1.70 (0.978) | 0.50 / 0.74 (0.987) | 2.2 / 2.3 | 0.31 / 0.53 (0.986) | 3.5 / 3.2 |
| hybrid: own subject | 0.98 | 1.44 / 2.05 (0.990) | 0.50 / 0.74 (0.987) | 2.8 / 2.8 | 0.31 / 0.53 (0.986) | 4.6 / 3.9 |
| hybrid: own subject | 0.99 | 1.44 / 2.05 (0.990) | 0.64 / 1.00 (0.992) | 2.2 / 2.1 | 0.41 / 0.66 (0.991) | 3.5 / 3.1 |

## 3,000,000 Cohere embeddings, 768 dimensions

The first 3,000,000 rows of `cohere_large_10m`, the data VectorDBBench uses: real embeddings that are harder to index than the Wikipedia ones: one direction holds half of all the variance. Two runs of seven rounds. No text, so no hybrid search, and `filter_column` was not measured.

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.69 / 0.83 (0.954) | 0.29 / 1.00 (0.953) | 2.4 / 0.8 |  |  |
| vector | 0.97 | 1.00 / 1.15 (0.974) | 0.50 / 0.65 (0.972) | 2.0 / 1.8 |  |  |
| vector | 0.98 | 1.81 / 2.01 (0.988) | 1.16 / 1.37 (0.984) | 1.6 / 1.5 |  |  |
| vector | 0.99 | 2.32 / 2.64 (0.992) | not reached |  |  |  |
| filtered: 1 in 10 | 0.95 | 2.12 / 3.08 (0.954) | 0.77 / 1.97 (0.950) | 2.7 / 1.6 |  |  |
| filtered: 1 in 10 | 0.97 | 2.71 / 4.15 (0.970) | 1.26 / 2.42 (0.971) | 2.1 / 1.7 |  |  |
| filtered: 1 in 10 | 0.98 | 3.89 / 5.73 (0.984) | 1.92 / 5.49 (0.981) | 2.0 / 1.0 |  |  |
| filtered: 1 in 10 | 0.99 | 24.36 / 32.95 (0.995) | not reached |  |  |  |
| filtered: own subject | 0.95 | 1.56 / 2.00 (0.953) | 0.64 / 1.45 (0.958) | 2.4 / 1.4 |  |  |
| filtered: own subject | 0.97 | 2.19 / 2.88 (0.971) | 0.87 / 1.83 (0.975) | 2.5 / 1.6 |  |  |
| filtered: own subject | 0.98 | 3.95 / 5.32 (0.986) | 1.14 / 2.07 (0.980) | 3.5 / 2.6 |  |  |
| filtered: own subject | 0.99 | not reached | 3.25 / 7.77 (0.991) |  |  |  |
| filtered: 1 in 100 | 0.95 | 0.78 / 1.12 (0.955) | 2.16 / 2.56 (0.989) | 0.4 / 0.4 |  |  |
| filtered: 1 in 100 | 0.97 | 0.98 / 1.34 (0.971) | 2.16 / 2.56 (0.989) | 0.5 / 0.5 |  |  |
| filtered: 1 in 100 | 0.98 | 1.26 / 1.67 (0.981) | 2.16 / 2.56 (0.989) | 0.6 / 0.7 |  |  |
| filtered: 1 in 100 | 0.99 | 2.36 / 2.93 (0.990) | 2.48 / 3.00 (0.993) | 1.0 / 1.0 |  |  |

ArteryDB indexed after every million rows, because adding all three million before the first `optimize` ran out of memory on this 15 GB machine. Qdrant Edge needed 21 GB of free disk for its indexing.

## Searches a second

Median of three rounds with threads, of two with processes at 999,000 rows, at 97% recall or a little above for vector search. Hybrid search runs at 95% recall for ArteryDB and 94% for Qdrant Edge. At 999,000 rows the four copies Qdrant Edge needs fill this machine's memory, which slows it down.

999,000 rows:

| Search | | ArteryDB | Qdrant Edge | Lead | ArteryDB p99 (ms) | Qdrant Edge p99 | ArteryDB memory (GB) | Qdrant Edge memory |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| vector | 1 thread | 5,106 | 2,255 | 2.3 | 0.29 | 0.66 | 1.0 | 5.9 |
| vector | 2 threads | 7,416 | 2,025 | 3.7 | 0.52 | 6.20 | 1.0 | 5.9 |
| vector | 4 threads | 10,318 | 2,098 | 4.9 | 0.76 | 17.14 | 1.0 | 5.9 |
| vector | 4 processes | 20,189 | 6,418 | 3.1 | 0.40 | 3.65 | 1.3 | 12.9 |
| filtered | 1 thread | 2,438 | 973 | 2.5 | 0.57 | 1.64 | 1.2 | 5.9 |
| filtered | 2 threads | 4,216 | 837 | 5.0 | 0.84 | 8.17 | 1.2 | 5.9 |
| filtered | 4 threads | 7,739 | 961 | 8.1 | 0.89 | 19.19 | 1.2 | 5.9 |
| filtered | 4 processes | 7,706 | 1,942 | 4.0 | 0.83 | 8.12 | 1.4 | 12.9 |
| hybrid | 1 thread | 1,388 | 456 | 3.0 | 1.91 | 5.29 | 1.2 | 5.9 |
| hybrid | 2 threads | 2,886 | 503 | 5.7 | 1.81 | 45.47 | 1.2 | 5.9 |
| hybrid | 4 threads | 3,894 | 503 | 7.7 | 2.98 | 33.52 | 1.2 | 5.9 |
| hybrid | 4 processes | 4,303 | 563 | 7.6 | 2.55 | 18.44 | 1.5 | 14.1 |

99,000 rows (*batch* is lists of 100 vectors a call, counted as 100 searches):

| Search | | ArteryDB | Qdrant Edge | Lead | ArteryDB p99 (ms) | Qdrant Edge p99 | ArteryDB memory (GB) | Qdrant Edge memory |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| vector | 1 thread | 8,360 | 4,638 | 1.8 | 0.25 | 0.44 | 0.2 | 2.0 |
| vector | 2 threads | 12,779 | 5,201 | 2.5 | 0.35 | 5.43 | 0.2 | 2.0 |
| vector | 4 threads | 11,530 | 4,832 | 2.4 | 2.57 | 15.96 | 0.2 | 2.0 |
| vector | 2 processes | 18,118 | 10,381 | 1.7 | 0.21 | 0.36 | 0.2 | 4.0 |
| vector | 4 processes | 34,786 | 19,432 | 1.8 | 0.23 | 0.56 | 0.3 | 8.0 |
| filtered | 1 thread | 6,872 | 3,023 | 2.3 | 0.26 | 0.63 | 0.2 | 2.0 |
| filtered | 2 threads | 11,780 | 3,255 | 3.6 | 0.36 | 5.73 | 0.2 | 2.0 |
| filtered | 4 threads | 10,831 | 2,897 | 3.7 | 2.48 | 16.77 | 0.2 | 2.0 |
| filtered | 2 processes | 14,524 | 4,456 | 3.3 | 0.23 | 0.88 | 0.2 | 4.0 |
| filtered | 4 processes | 22,635 | 10,185 | 2.2 | 0.30 | 0.90 | 0.3 | 8.0 |
| hybrid | 1 thread | 3,011 | 951 | 3.2 | 0.67 | 1.74 | 0.2 | 2.0 |
| hybrid | 2 threads | 6,365 | 1,032 | 6.2 | 0.60 | 19.43 | 0.2 | 2.0 |
| hybrid | 4 threads | 7,831 | 812 | 9.6 | 0.90 | 17.38 | 0.2 | 2.0 |
| hybrid | 2 processes | 7,095 | 2,041 | 3.5 | 0.60 | 1.95 | 0.2 | 4.0 |
| hybrid | 4 processes | 11,450 | 5,173 | 2.2 | 0.71 | 2.04 | 0.4 | 8.0 |
| batch | 1 thread | 20,500 | 7,867 | 2.6 | 7.80 | 17.35 | 0.2 | 2.0 |
| batch | 2 threads | 28,200 | 7,900 | 3.6 | 11.84 | 29.78 | 0.2 | 2.0 |
| batch | 4 threads | 25,433 | 7,633 | 3.3 | 31.02 | 130.50 | 0.2 | 2.0 |
| batch | 2 processes | 31,533 | 14,100 | 2.2 | 10.89 | 21.25 | 0.2 | 4.0 |
| batch | 4 processes | 38,200 | 22,267 | 1.7 | 21.32 | 34.66 | 0.4 | 8.0 |

Only one process can open a Qdrant Edge shard, so four processes there means four copies of the table. ArteryDB's processes share one.

## Adding rows

Into an empty table, 768 dimensions with text and labels, median of three rounds. ArteryDB makes every call durable before it returns. Qdrant Edge does that only with a flush, so that column is the like-for-like one.

| Rows a call | ArteryDB (rows/s) | Qdrant Edge, no flush | Qdrant Edge, flush every call | First search after: ArteryDB (ms) | Qdrant Edge | Later searches, p50: ArteryDB | Qdrant Edge |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1,332 | 8,316 | 119 | 0.5 | 0.8 | 0.24 | 0.21 |
| 100 | 55,597 | 8,225 | 4,345 | 20.5 | 4.5 | 0.52 | 1.52 |
| 1,000 | 136,295 | 7,955 | 6,662 | 38.0 | 11.8 | 0.82 | 2.85 |
| 10,000 | 107,868 | 8,167 | 7,555 | 38.9 | 8.5 | 0.73 | 2.83 |

The searches come right after the adding, before any indexing.

## Building, memory and disk

| Rows | Engine | Adding (s) | Indexing (s) | Peak memory of its own (GB) | Disk (GB) | Without old versions |
| --- | --- | --- | --- | --- | --- | --- |
| 99,000 | ArteryDB | 1 | 17 | 1.2 | 0.55 | 0.18 |
| 99,000 | ArteryDB, `filter_column` | 1 | 23 | 1.2 | 0.56 | 0.19 |
| 99,000 | Qdrant Edge | 15 | 23 | 0.8 | 0.96 | 0.96 |
| 999,000 | ArteryDB | 11 | 213 | 7.4 | 5.43 | 1.74 |
| 999,000 | ArteryDB, `filter_column` | 11 | 279 | 7.4 | 5.49 | 1.80 |
| 999,000 | Qdrant Edge | 168 | 321 | 3.4 | 5.81 | 5.81 |
| 3,000,000 | ArteryDB | 26 | 1436 | 9.9 | 8.53 | 3.24 |
| 3,000,000 | Qdrant Edge | 474 | 944 | 6.7 | 12.82 | 12.82 |

- Peak memory leaves out mapped files, which the system can drop. *Without old versions* is after `cleanup_old_versions`. Otherwise a table keeps old versions for 7 days.
- At 3,000,000 rows Qdrant Edge's adding time comes from an earlier run the same day, and its indexing was started again after a first try ran out of disk, so it may be a little low. In that earlier run it took 1,146 s.
- Opening, first result and memory while searching are in [wiki-1m](wiki-1m.md) and [wiki-100k](wiki-100k.md), which also have LanceDB and USearch.

## What this does not show

- One machine, without AVX-512, and only Linux.
- Qdrant's server was not measured, only its embedded version.
- Only the top 10, and only 768 dimensions.
- Wikipedia hides failures that harder data shows. Until PR 110 ArteryDB found 41% of the right rows on the Cohere vectors at effort 64, where it found 95% on Wikipedia. Tables built before it need `create_index()` again.
