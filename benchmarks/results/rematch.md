# The rematch: ArteryDB against Qdrant Edge

2026-12-25, ArteryDB at 46fecd9 unless a section says otherwise, Qdrant Edge 0.10.0 (the newest on PyPI). Intel Xeon at 2.1 GHz, 4 cores, 15 GB of memory, Linux, Python 3.13. Both engines keep the vectors as int8 and return the top 10. How it is measured: [The rematch](../README.md#the-rematch).

Both engines run in one process and take turns, because this machine's speed drifts by half and more within minutes. Times are comparable within a table, not between tables. Qdrant Edge runs with its 4-bit TurboQuant codes and oversampling 2, which was its fastest setup at a million rows.

**At equal recall ArteryDB is about twice as fast as Qdrant Edge at vector search and two to four times as fast at hybrid search. At 999,000 rows its median is ahead in every kind of search measured except one, which is close. On 3,000,000 harder rows it loses one filter and does not reach 99% recall with int8.**

Where ArteryDB wins (median times):

- **Vector search**: 1.8 to 2.2 times as fast at 999,000 rows, from 95 to 99% recall, and 1.7 to 2.1 times at 99,000. At 3,000,000 harder rows, 2.0 to 2.3 times at 95 and 97%, and 1.3 times at 98%.
- **Hybrid search**: 2.1 to 4.3 times at 999,000 rows and 95% recall.
- **Filters**: 1.1 to 4.4 times at 999,000 rows and 95% recall, and more at higher recall or with [`filter_column`](../../bindings/python/README.md) on the filtered column.
- **Filters that have nothing to do with the query's subject**: 3.6 times at 999,000 rows. At 3,000,000 rows ArteryDB finds 95% in 14 ms, and Qdrant Edge gets 87% in 17 ms or 92% in 102 ms.
- **Threads and processes**: 4 threads do about 10,000 vector searches a second at 999,000 rows, against 2,100. Four processes do 20,000 against 6,400, in a tenth of the memory.
- **Opening a table**: 2.4 ms against 4.5 s at 999,000 rows.
- **Adding rows** in batches, memory while searching (1.0 against 5.8 GB) and disk once old versions are cleaned up (1.7 against 5.8 GB).

Where Qdrant Edge wins or draws:

- **A filter that keeps 1 row in 100, at 3,000,000 rows**: ArteryDB takes 1.4 times as long at 95% recall, 1.2 times at 97% and 1.05 times at 98%. The slowest 1% take 1.8 times as long at 95%. At 99% it is ahead.
- **99% recall on the 3,000,000 Cohere vectors**: Qdrant Edge gets there in 2.3 ms. ArteryDB with int8 vectors does not, up to effort 512. With f16 vectors it does, about level (2.2 against 2.4 ms, p99 2.9 against 2.6), for 1.7 times the disk space.
- **A filter that keeps 1 row in 1,000**: about level (0.22 against 0.20 ms at 999,000 rows).
- **The slowest 1% of filtered searches at 99,000 rows, without `filter_column`**: at 95% recall, p99 is 0.50 against 0.30 ms for 1 row in 10, 1.35 against 0.76 for another subject, and 1.24 against 0.31 for the price range. The medians there are ahead.
- **Memory while building**: ArteryDB needs 7.6 GB of its own at 999,000 rows, Qdrant Edge 3.4 to 5.8.
- **The first search after adding rows**: 21 to 39 ms against 5 to 12 after adding 10,000 to 20,000 rows. The searches after it are three times as fast as Qdrant Edge's.
- **Adding rows one by one without waiting for the disk**, which ArteryDB does not offer.

## 999,000 passages of Wikipedia, 768 dimensions

Two runs of seven rounds, 1,000 queries each. *Own subject* filters on a label that follows the subject of the query, *other subject* on one that does not.

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.32 / 0.43 (0.958) | 0.16 / 0.22 (0.961) | 2.0 / 2.0 |  |  |
| vector | 0.97 | 0.39 / 0.50 (0.970) | 0.20 / 0.26 (0.973) | 2.0 / 1.9 |  |  |
| vector | 0.98 | 0.53 / 0.64 (0.982) | 0.24 / 0.35 (0.980) | 2.2 / 1.8 |  |  |
| vector | 0.99 | 0.75 / 0.95 (0.992) | 0.42 / 0.56 (0.991) | 1.8 / 1.7 |  |  |
| filtered: 1 in 2 | 0.95 | 1.03 / 1.42 (0.951) | 0.24 / 0.34 (0.967) | 4.4 / 4.2 |  |  |
| filtered: 1 in 2 | 0.97 | 1.53 / 1.95 (0.971) | 0.28 / 0.38 (0.975) | 5.5 / 5.2 |  |  |
| filtered: 1 in 2 | 0.98 | 2.22 / 2.85 (0.982) | 0.35 / 0.44 (0.985) | 6.3 / 6.4 |  |  |
| filtered: 1 in 2 | 0.99 | 4.08 / 5.27 (0.991) | 0.58 / 0.71 (0.991) | 7.1 / 7.4 |  |  |
| filtered: 1 in 10 | 0.95 | 0.79 / 1.00 (0.954) | 0.46 / 0.61 (0.969) | 1.7 / 1.6 | 0.28 / 0.35 (0.951) | 2.8 / 2.8 |
| filtered: 1 in 10 | 0.97 | 1.07 / 1.30 (0.974) | 0.56 / 0.74 (0.979) | 1.9 / 1.7 | 0.43 / 0.53 (0.970) | 2.5 / 2.4 |
| filtered: 1 in 10 | 0.98 | 1.46 / 1.76 (0.981) | 0.66 / 0.82 (0.982) | 2.2 / 2.2 | 0.76 / 0.84 (0.983) | 1.9 / 2.1 |
| filtered: 1 in 10 | 0.99 | 2.56 / 3.12 (0.991) | 1.15 / 1.52 (0.991) | 2.2 / 2.0 | not reached |  |
| filtered: 1 in 100 | 0.95 | 0.55 / 0.68 (0.957) | 0.50 / 0.54 (0.953) | 1.1 / 1.3 | 0.21 / 0.35 (0.955) | 2.6 / 2.0 |
| filtered: 1 in 100 | 0.97 | 0.70 / 0.87 (0.973) | 0.52 / 0.91 (0.977) | 1.3 / 1.0 | 0.29 / 0.35 (0.971) | 2.4 / 2.5 |
| filtered: 1 in 100 | 0.98 | 0.96 / 1.22 (0.984) | 0.54 / 0.89 (0.980) | 1.8 / 1.4 | 0.39 / 0.44 (0.981) | 2.5 / 2.8 |
| filtered: 1 in 100 | 0.99 | 1.41 / 1.83 (0.990) | 0.69 / 1.03 (0.992) | 2.0 / 1.8 | 0.63 / 0.75 (0.990) | 2.2 / 2.4 |
| filtered: 1 in 1,000 | 0.95 | 0.20 / 0.25 (1.000) | 0.22 / 0.27 (0.995) | 0.9 / 0.9 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.20 / 0.25 (1.000) | 0.22 / 0.27 (0.995) | 0.9 / 0.9 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.20 / 0.25 (1.000) | 0.22 / 0.27 (0.995) | 0.9 / 0.9 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.20 / 0.25 (1.000) | 0.22 / 0.27 (0.995) | 0.9 / 0.9 |  |  |
| filtered: own subject | 0.95 | 0.69 / 0.89 (0.956) | 0.33 / 0.52 (0.964) | 2.1 / 1.7 | 0.25 / 0.35 (0.964) | 2.8 / 2.6 |
| filtered: own subject | 0.97 | 0.92 / 1.15 (0.970) | 0.38 / 0.62 (0.975) | 2.4 / 1.9 | 0.29 / 0.41 (0.977) | 3.1 / 2.8 |
| filtered: own subject | 0.98 | 1.32 / 1.66 (0.983) | 0.43 / 0.68 (0.982) | 3.0 / 2.4 | 0.34 / 0.45 (0.982) | 3.8 / 3.7 |
| filtered: own subject | 0.99 | 1.93 / 2.40 (0.990) | 0.59 / 0.92 (0.990) | 3.3 / 2.6 | 0.54 / 0.67 (0.990) | 3.6 / 3.6 |
| filtered: other subject | 0.95 | 3.89 / 4.48 (0.960) | 1.07 / 2.84 (0.953) | 3.6 / 1.6 | 0.76 / 0.87 (0.952) | 5.1 / 5.1 |
| filtered: other subject | 0.97 | 12.24 / 15.55 (0.986) | 1.72 / 3.52 (0.975) | 7.1 / 4.4 | 1.26 / 1.40 (0.971) | 9.7 / 11.1 |
| filtered: other subject | 0.98 | 12.24 / 15.55 (0.986) | 2.27 / 2.59 (0.982) | 5.4 / 6.0 | not reached |  |
| filtered: price below 300 of 1,000 | 0.95 | 0.98 / 1.19 (0.952) | 0.40 / 0.50 (0.965) | 2.4 / 2.4 |  |  |
| filtered: price below 300 of 1,000 | 0.97 | 1.68 / 1.99 (0.976) | 0.49 / 0.60 (0.976) | 3.5 / 3.3 |  |  |
| filtered: price below 300 of 1,000 | 0.98 | 2.40 / 2.82 (0.986) | 0.56 / 0.66 (0.980) | 4.3 / 4.3 |  |  |
| filtered: price below 300 of 1,000 | 0.99 | 3.07 / 3.63 (0.991) | 0.86 / 1.13 (0.990) | 3.6 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.95 | 2.63 / 3.08 (0.954) | 0.63 / 0.82 (0.956) | 4.2 / 3.8 |  |  |
| filtered: 1 in 10 and price below 300 | 0.97 | 6.37 / 8.34 (0.975) | 0.85 / 1.06 (0.972) | 7.5 / 7.9 |  |  |
| filtered: 1 in 10 and price below 300 | 0.98 | 16.05 / 21.00 (0.997) | 1.15 / 1.41 (0.981) | 14.0 / 14.9 |  |  |
| filtered: 1 in 10 and price below 300 | 0.99 | 16.05 / 21.00 (0.997) | 1.21 / 1.77 (0.990) | 13.3 / 11.9 |  |  |
| hybrid | 0.95 | 1.44 / 3.87 (0.970) | 0.37 / 1.56 (0.960) | 3.9 / 2.5 |  |  |
| hybrid | 0.97 | not reached | 0.47 / 1.71 (0.973) |  |  |  |
| hybrid: 1 in 10 | 0.95 | 2.25 / 4.97 (0.966) | 1.05 / 1.53 (0.973) | 2.1 / 3.2 | 0.53 / 1.54 (0.951) | 4.2 / 3.2 |
| hybrid: 1 in 10 | 0.97 | 15.74 / 22.19 (0.979) | 1.05 / 1.53 (0.973) | 15.0 / 14.5 | not reached |  |
| hybrid: own subject | 0.95 | 2.19 / 5.47 (0.971) | 0.73 / 1.50 (0.973) | 3.0 / 3.7 | 0.50 / 1.45 (0.966) | 4.4 / 3.8 |
| hybrid: own subject | 0.97 | 2.19 / 5.47 (0.971) | 0.73 / 1.50 (0.973) | 3.0 / 3.7 | 0.59 / 1.54 (0.975) | 3.7 / 3.6 |

*Not reached* means no setting we tried gets there. Efforts go up in steps, so an engine can land above the goal: Qdrant Edge's 0.997 with two filters and 0.986 on another subject come from ACORN, its only setting that gets that far there. Hybrid recall is the overlap with the exact nearest rows fused with the engine's own text ranking.

## 99,000 passages of Wikipedia

Two runs of nine rounds.

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.17 / 0.21 (0.962) | 0.08 / 0.11 (0.971) | 2.0 / 1.9 |  |  |
| vector | 0.97 | 0.17 / 0.21 (0.973) | 0.08 / 0.11 (0.971) | 2.1 / 1.9 |  |  |
| vector | 0.98 | 0.19 / 0.23 (0.981) | 0.10 / 0.13 (0.983) | 2.0 / 1.8 |  |  |
| vector | 0.99 | 0.23 / 0.27 (0.990) | 0.14 / 0.17 (0.991) | 1.7 / 1.6 |  |  |
| filtered: 1 in 2 | 0.95 | 0.31 / 0.43 (0.962) | 0.11 / 0.15 (0.980) | 2.8 / 2.8 |  |  |
| filtered: 1 in 2 | 0.97 | 0.36 / 0.47 (0.973) | 0.11 / 0.15 (0.980) | 3.2 / 3.1 |  |  |
| filtered: 1 in 2 | 0.98 | 0.45 / 0.56 (0.982) | 0.14 / 0.17 (0.988) | 3.3 / 3.2 |  |  |
| filtered: 1 in 2 | 0.99 | 0.64 / 0.77 (0.992) | 0.16 / 0.21 (0.992) | 4.0 / 3.7 |  |  |
| filtered: 1 in 10 | 0.95 | 0.24 / 0.30 (0.969) | 0.22 / 0.50 (0.983) | 1.1 / 0.6 | 0.11 / 0.14 (0.969) | 2.1 / 2.1 |
| filtered: 1 in 10 | 0.97 | 0.27 / 0.32 (0.978) | 0.22 / 0.50 (0.983) | 1.2 / 0.6 | 0.13 / 0.15 (0.979) | 2.1 / 2.1 |
| filtered: 1 in 10 | 0.98 | 0.28 / 0.34 (0.985) | 0.22 / 0.50 (0.983) | 1.3 / 0.7 | 0.14 / 0.17 (0.984) | 2.0 / 2.0 |
| filtered: 1 in 10 | 0.99 | 0.38 / 0.45 (0.992) | 0.34 / 0.48 (0.991) | 1.1 / 0.9 | 0.17 / 0.20 (0.990) | 2.2 / 2.2 |
| filtered: 1 in 100 | 0.95 | 0.17 / 0.20 (1.000) | 0.13 / 0.16 (0.996) | 1.3 / 1.3 | 0.09 / 0.17 (0.967) | 1.9 / 1.2 |
| filtered: 1 in 100 | 0.97 | 0.17 / 0.20 (1.000) | 0.13 / 0.16 (0.996) | 1.3 / 1.3 | 0.11 / 0.15 (0.988) | 1.5 / 1.3 |
| filtered: 1 in 100 | 0.98 | 0.17 / 0.20 (1.000) | 0.13 / 0.16 (0.996) | 1.3 / 1.3 | 0.11 / 0.15 (0.988) | 1.5 / 1.3 |
| filtered: 1 in 100 | 0.99 | 0.17 / 0.20 (1.000) | 0.13 / 0.16 (0.996) | 1.3 / 1.3 | 0.14 / 0.17 (0.996) | 1.2 / 1.2 |
| filtered: 1 in 1,000 | 0.95 | 0.12 / 0.14 (1.000) | 0.08 / 0.09 (0.996) | 1.5 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.12 / 0.14 (1.000) | 0.08 / 0.09 (0.996) | 1.5 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.12 / 0.14 (1.000) | 0.08 / 0.09 (0.996) | 1.5 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.12 / 0.14 (1.000) | 0.08 / 0.09 (0.996) | 1.5 / 1.5 |  |  |
| filtered: own subject | 0.95 | 0.21 / 0.27 (0.955) | 0.16 / 0.28 (0.981) | 1.4 / 1.0 | 0.11 / 0.14 (0.971) | 2.0 / 1.9 |
| filtered: own subject | 0.97 | 0.25 / 0.32 (0.976) | 0.16 / 0.28 (0.981) | 1.6 / 1.1 | 0.11 / 0.14 (0.971) | 2.3 / 2.3 |
| filtered: own subject | 0.98 | 0.28 / 0.35 (0.982) | 0.16 / 0.28 (0.981) | 1.8 / 1.2 | 0.12 / 0.15 (0.984) | 2.2 / 2.3 |
| filtered: own subject | 0.99 | 0.44 / 0.56 (0.991) | 0.24 / 0.37 (0.992) | 1.8 / 1.5 | 0.17 / 0.21 (0.991) | 2.5 / 2.7 |
| filtered: other subject | 0.95 | 0.62 / 0.76 (0.960) | 0.31 / 1.35 (0.959) | 2.0 / 0.6 | 0.18 / 0.34 (0.958) | 3.5 / 2.2 |
| filtered: other subject | 0.97 | 0.79 / 0.94 (0.975) | 0.41 / 1.42 (0.982) | 1.9 / 0.7 | 0.21 / 0.48 (0.971) | 3.7 / 2.0 |
| filtered: other subject | 0.98 | 0.89 / 1.06 (0.981) | 0.41 / 1.42 (0.982) | 2.2 / 0.8 | 0.28 / 0.33 (0.981) | 3.2 / 3.2 |
| filtered: other subject | 0.99 | 1.41 / 1.72 (0.992) | 0.45 / 1.49 (0.992) | 3.1 / 1.2 | 0.48 / 0.61 (0.991) | 2.9 / 2.8 |
| filtered: price below 300 of 1,000 | 0.95 | 0.26 / 0.31 (0.958) | 0.17 / 1.24 (0.982) | 1.5 / 0.2 |  |  |
| filtered: price below 300 of 1,000 | 0.97 | 0.31 / 0.37 (0.974) | 0.17 / 1.24 (0.982) | 1.8 / 0.3 |  |  |
| filtered: price below 300 of 1,000 | 0.98 | 0.34 / 0.41 (0.981) | 0.17 / 1.24 (0.982) | 2.0 / 0.3 |  |  |
| filtered: price below 300 of 1,000 | 0.99 | 0.48 / 0.56 (0.990) | 0.23 / 0.29 (0.991) | 2.1 / 1.9 |  |  |
| filtered: 1 in 10 and price below 300 | 0.95 | 0.74 / 0.82 (0.972) | 0.21 / 0.25 (0.995) | 3.5 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.97 | 0.74 / 0.82 (0.972) | 0.21 / 0.25 (0.995) | 3.5 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.98 | 0.75 / 0.82 (0.981) | 0.21 / 0.25 (0.995) | 3.6 / 3.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.99 | 0.82 / 1.27 (0.991) | 0.21 / 0.25 (0.995) | 3.9 / 5.0 |  |  |
| hybrid | 0.95 | 0.50 / 0.73 (0.954) | 0.21 / 0.41 (0.980) | 2.4 / 1.8 |  |  |
| hybrid | 0.97 | 0.56 / 0.80 (0.972) | 0.21 / 0.41 (0.980) | 2.7 / 1.9 |  |  |
| hybrid | 0.98 | 0.81 / 1.06 (0.988) | 0.28 / 0.52 (0.985) | 2.9 / 2.1 |  |  |
| hybrid: 1 in 10 | 0.95 | 0.69 / 1.11 (0.957) | 0.34 / 0.54 (0.969) | 2.0 / 2.1 | 0.23 / 0.41 (0.976) | 3.0 / 2.7 |
| hybrid: 1 in 10 | 0.97 | 0.98 / 1.39 (0.986) | 0.38 / 0.61 (0.975) | 2.6 / 2.3 | 0.23 / 0.41 (0.976) | 4.3 / 3.4 |
| hybrid: 1 in 10 | 0.98 | 0.98 / 1.39 (0.986) | not reached |  | 0.30 / 0.51 (0.981) | 3.3 / 2.7 |
| hybrid: own subject | 0.95 | 0.80 / 1.27 (0.960) | 0.48 / 0.66 (0.987) | 1.7 / 1.9 | 0.26 / 0.43 (0.986) | 3.0 / 3.0 |
| hybrid: own subject | 0.97 | 0.83 / 1.29 (0.977) | 0.48 / 0.66 (0.987) | 1.7 / 2.0 | 0.26 / 0.43 (0.986) | 3.2 / 3.0 |
| hybrid: own subject | 0.98 | 1.12 / 1.61 (0.990) | 0.48 / 0.66 (0.987) | 2.3 / 2.4 | 0.26 / 0.43 (0.986) | 4.2 / 3.8 |
| hybrid: own subject | 0.99 | not reached | not reached |  | 0.35 / 0.53 (0.991) |  |

## 3,000,000 Cohere embeddings, 768 dimensions

The first 3,000,000 rows of `cohere_large_10m`, the data VectorDBBench uses: real embeddings that are harder to index than the Wikipedia ones, because one direction holds half of all the variance. Two runs of seven rounds. No text, so no hybrid search, and `filter_column` was not measured. Plain vector search and *other subject* ran at 2189916, whose code for them is the same.

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.69 / 0.84 (0.954) | 0.30 / 0.68 (0.952) | 2.3 / 1.2 |  |  |
| vector | 0.97 | 1.02 / 1.17 (0.974) | 0.50 / 0.67 (0.972) | 2.0 / 1.8 |  |  |
| vector | 0.98 | 1.82 / 2.03 (0.988) | 1.36 / 1.79 (0.984) | 1.3 / 1.1 |  |  |
| vector | 0.99 | 2.32 / 2.59 (0.992) | not reached |  |  |  |
| filtered: 1 in 10 | 0.95 | 2.00 / 2.88 (0.954) | 0.75 / 2.14 (0.950) | 2.7 / 1.3 |  |  |
| filtered: 1 in 10 | 0.97 | 2.53 / 3.85 (0.970) | 1.11 / 2.26 (0.970) | 2.3 / 1.7 |  |  |
| filtered: 1 in 10 | 0.98 | 3.54 / 5.06 (0.984) | 1.69 / 3.55 (0.981) | 2.1 / 1.4 |  |  |
| filtered: 1 in 10 | 0.99 | 22.36 / 28.66 (0.995) | not reached |  |  |  |
| filtered: own subject | 0.95 | 1.52 / 2.06 (0.953) | 0.65 / 1.48 (0.957) | 2.3 / 1.4 |  |  |
| filtered: own subject | 0.97 | 2.13 / 2.94 (0.971) | 0.82 / 1.61 (0.974) | 2.6 / 1.8 |  |  |
| filtered: own subject | 0.98 | 3.76 / 4.99 (0.986) | 1.19 / 2.23 (0.980) | 3.2 / 2.2 |  |  |
| filtered: other subject | 0.95 | not reached | 13.93 / 58.28 (0.952) |  |  |  |
| filtered: other subject | 0.97 | not reached | 14.60 / 66.60 (0.978) |  |  |  |
| filtered: 1 in 100 | 0.95 | 0.77 / 1.15 (0.955) | 1.05 / 2.12 (0.962) | 0.7 / 0.5 |  |  |
| filtered: 1 in 100 | 0.97 | 0.95 / 1.29 (0.971) | 1.16 / 1.24 (0.973) | 0.8 / 1.0 |  |  |
| filtered: 1 in 100 | 0.98 | 1.19 / 1.54 (0.981) | 1.25 / 1.76 (0.988) | 0.9 / 0.9 |  |  |
| filtered: 1 in 100 | 0.99 | 2.22 / 2.67 (0.990) | 1.55 / 2.34 (0.991) | 1.4 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.95 | 0.51 / 0.64 (1.000) | 0.49 / 0.65 (0.994) | 1.0 / 1.0 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.51 / 0.64 (1.000) | 0.49 / 0.65 (0.994) | 1.0 / 1.0 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.51 / 0.64 (1.000) | 0.49 / 0.65 (0.994) | 1.0 / 1.0 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.51 / 0.64 (1.000) | 0.49 / 0.65 (0.994) | 1.0 / 1.0 |  |  |

ArteryDB indexed after every million rows, because adding all three million before the first `optimize` ran out of memory on this 15 GB machine. Qdrant Edge needed 21 GB of free disk for its indexing.

*Other subject* is *not reached* by Qdrant Edge even with settings beyond those of the other tests, on 200 queries: 87% in 17 ms at effort 2,048, and 92% in 102 ms with ACORN at effort 1,024.

The same rows with f16 vectors in ArteryDB (at b17de2b, where plain search is the same), again next to Qdrant Edge:

| Search | Recall | Qdrant Edge | ArteryDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.72 / 0.88 (0.954) | 0.55 / 0.97 (0.956) | 1.3 / 0.9 |  |  |
| vector | 0.97 | 1.05 / 1.30 (0.974) | 0.82 / 1.28 (0.971) | 1.3 / 1.0 |  |  |
| vector | 0.98 | 1.84 / 2.10 (0.988) | 1.23 / 1.69 (0.981) | 1.5 / 1.2 |  |  |
| vector | 0.99 | 2.37 / 2.64 (0.992) | 2.23 / 2.93 (0.990) | 1.1 / 0.9 |  |  |

## Searches a second

Measured at 2fbf5d9. Median of three rounds with threads, of two with processes at 999,000 rows, at 97% recall or a little above for vector search. Hybrid search runs at 95% recall for ArteryDB and 94% for Qdrant Edge. At 999,000 rows the four copies Qdrant Edge needs fill this machine's memory, which slows it down.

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

Into an empty table, 768 dimensions with text and labels, median of three rounds. Measured at 2fbf5d9. ArteryDB makes every call durable before it returns. Qdrant Edge does that only with a flush, so that column is the like-for-like one.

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
| 99,000 | ArteryDB | 1 | 17 | 1.1 | 0.55 | 0.18 |
| 99,000 | ArteryDB, `filter_column` | 1 | 21 | 1.1 | 0.56 | 0.19 |
| 99,000 | Qdrant Edge | 14 | 21 | 0.8 | 0.96 | 0.96 |
| 999,000 | ArteryDB | 11 | 210 | 7.6 | 5.43 | 1.75 |
| 999,000 | ArteryDB, `filter_column` | 11 | 282 | 7.8 | 5.49 | 1.81 |
| 999,000 | Qdrant Edge | 172 | 360 | 5.8 | 5.81 | 5.81 |
| 3,000,000 | ArteryDB | 29 | 1472 | 10.3 | 8.54 | 3.25 |
| 3,000,000 | ArteryDB f16 | 24 | 1550 | 11.5 | 7.11 | 5.55 |
| 3,000,000 | Qdrant Edge | 474 | 944 | 6.7 | 12.82 | 12.82 |

- Peak memory leaves out mapped files, which the system can drop. *Without old versions* is after `cleanup_old_versions`. Otherwise a table keeps old versions for 7 days.
- At 3,000,000 rows Qdrant Edge's adding time comes from an earlier run the same day, and its indexing was started again after a first try ran out of disk, so it may be a little low. In that earlier run it took 1,146 s.
- Qdrant Edge's peak at 999,000 rows was 3.4 GB in one build and 5.8 in another.
- Opening, first result and memory while searching are in [wiki-1m](wiki-1m.md) and [wiki-100k](wiki-100k.md), measured at 2fbf5d9, which also have LanceDB and USearch. ArteryDB's tables here were built at b17de2b (3,000,000 rows), 2189916 (999,000) and 46fecd9 (99,000), which build the same way.

## What this does not show

- One machine, without AVX-512, and only Linux.
- Qdrant's server was not measured, only its embedded version.
- Only the top 10, and only 768 dimensions.
- Wikipedia hides failures that harder data shows. Until PR 110, ArteryDB found 41% of the right rows on the Cohere vectors at effort 64, where it found 95% on Wikipedia. Tables built before it need `create_index()` again.
