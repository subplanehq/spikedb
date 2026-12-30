# The rematch: SpikeDB against Qdrant Edge

2026-12-25, SpikeDB at 85d3311 unless a section says otherwise, Qdrant Edge 0.10.0 (the newest on PyPI). Intel Xeon at 2.1 GHz, 4 cores, 15 GB of memory, Linux, Python 3.13. Both engines keep the vectors as int8 and return the top 10. How it is measured: [The rematch](../README.md#the-rematch).

Both engines run in one process and take turns, because this machine's speed drifts by half and more within minutes. Times are comparable within a table, not between tables. Qdrant Edge runs with its 4-bit TurboQuant codes and oversampling 2, which was its fastest setup at a million rows.

**At equal recall SpikeDB is about twice as fast as Qdrant Edge at vector search and two to four times as fast at hybrid search. At 999,000 rows its median is ahead in every kind of search measured except one, which is close. On 3,000,000 harder rows it loses one filter and does not reach 99% recall with int8.**

Where SpikeDB wins (median times):

- **Vector search**: 1.8 to 2.2 times as fast at 999,000 rows, from 95 to 99% recall, and 1.7 to 2.1 times at 99,000. At 3,000,000 harder rows, 2.0 to 2.3 times at 95 and 97%, and 1.3 times at 98%.
- **Hybrid search**: 2.4 to 4.3 times at 999,000 rows and 95% recall.
- **Filters**: 1.1 to 4.6 times at 999,000 rows and 95% recall, but for the one below that keeps 1 row in 1,000, and mostly more at higher recall or with [`filter_column`](../../bindings/python/README.md) on the filtered column.
- **Filters that have nothing to do with the query's subject**: 3.8 times at 999,000 rows. At 3,000,000 rows SpikeDB finds 97% in 18 ms, and Qdrant Edge gets 87% in 17 ms or 92% in 102 ms.
- **Threads and processes**: 4 threads do about 10,000 vector searches a second at 999,000 rows, against 2,100. Four processes do 20,000 against 6,400, in a tenth of the memory.
- **Opening a table**: 2.4 ms against 4.5 s at 999,000 rows.
- **Adding rows** in batches, memory while searching (1.0 against 5.8 GB) and disk once old versions are cleaned up (1.7 against 5.8 GB).

Where Qdrant Edge wins or draws:

- **A filter that keeps 1 row in 100, at 3,000,000 rows**: SpikeDB takes 1.4 times as long at 95% recall, 1.3 times at 97% and 1.2 times at 98%. The slowest 1% take 2.6 times as long at 95% at 85d3311, where PR 117 made them slower (it was 1.8 times at 46fecd9). At 99% it is ahead.
- **99% recall on the 3,000,000 Cohere vectors**: Qdrant Edge gets there in 2.3 ms. SpikeDB with int8 vectors does not, up to effort 512. With f16 vectors it does, about level (2.2 against 2.4 ms, p99 2.9 against 2.6), for 1.7 times the disk space.
- **A filter that keeps 1 row in 1,000**: about level (0.21 against 0.20 ms at 999,000 rows, 0.59 against 0.55 at 3,000,000).
- **The slowest 1% of filtered searches at 99,000 rows, without `filter_column`**: at 95% recall, p99 is 0.55 against 0.35 ms for 1 row in 10, 1.09 against 0.83 for another subject, and 0.36 against 0.32 for the query's own subject. The medians there are ahead, and so is p99 with `filter_column`.
- **Filtered hybrid search at 98 to 99% recall at 99,000 rows, without `filter_column`**: SpikeDB does not reach 98% with 1 row in 10, or 99% with the query's own subject, and Qdrant Edge does (1.2 ms). With `filter_column` SpikeDB reaches both, in 0.33 and 0.37 ms.
- **Memory while building**: SpikeDB needs 7.6 GB of its own at 999,000 rows, Qdrant Edge 3.4 to 5.8.
- **The first search after adding rows**: 21 to 39 ms against 5 to 12 after adding 10,000 to 20,000 rows. The searches after it are three times as fast as Qdrant Edge's.
- **Adding rows one by one without waiting for the disk**, which SpikeDB does not offer.

## 999,000 passages of Wikipedia, 768 dimensions

Two runs of seven rounds, 1,000 queries each. *Own subject* filters on a label that follows the subject of the query, *other subject* on one that does not. Vector and hybrid search without a filter ran at 46fecd9, whose code for them is the same.

| Search | Recall | Qdrant Edge | SpikeDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.32 / 0.43 (0.958) | 0.16 / 0.22 (0.961) | 2.0 / 2.0 |  |  |
| vector | 0.97 | 0.39 / 0.50 (0.970) | 0.20 / 0.26 (0.973) | 2.0 / 1.9 |  |  |
| vector | 0.98 | 0.53 / 0.64 (0.982) | 0.24 / 0.35 (0.980) | 2.2 / 1.8 |  |  |
| vector | 0.99 | 0.75 / 0.95 (0.992) | 0.42 / 0.56 (0.991) | 1.8 / 1.7 |  |  |
| filtered: 1 in 2 | 0.95 | 1.08 / 1.39 (0.951) | 0.28 / 0.38 (0.967) | 3.9 / 3.7 |  |  |
| filtered: 1 in 2 | 0.97 | 1.53 / 1.90 (0.971) | 0.31 / 0.43 (0.975) | 4.9 / 4.4 |  |  |
| filtered: 1 in 2 | 0.98 | 2.23 / 2.79 (0.982) | 0.35 / 0.50 (0.985) | 6.3 / 5.6 |  |  |
| filtered: 1 in 2 | 0.99 | 4.12 / 5.14 (0.991) | 0.58 / 0.82 (0.991) | 7.1 / 6.3 |  |  |
| filtered: 1 in 10 | 0.95 | 0.84 / 1.02 (0.954) | 0.46 / 0.60 (0.969) | 1.8 / 1.7 | 0.27 / 0.33 (0.951) | 3.1 / 3.1 |
| filtered: 1 in 10 | 0.97 | 1.14 / 1.40 (0.974) | 0.56 / 0.74 (0.979) | 2.0 / 1.9 | 0.39 / 0.45 (0.970) | 3.0 / 3.1 |
| filtered: 1 in 10 | 0.98 | 1.54 / 1.85 (0.981) | 0.66 / 0.82 (0.982) | 2.3 / 2.3 | 0.62 / 0.73 (0.983) | 2.5 / 2.5 |
| filtered: 1 in 10 | 0.99 | 2.71 / 3.27 (0.991) | 1.14 / 1.33 (0.991) | 2.4 / 2.5 | not reached |  |
| filtered: 1 in 100 | 0.95 | 0.55 / 0.65 (0.957) | 0.49 / 0.53 (0.953) | 1.1 / 1.2 | 0.19 / 0.32 (0.955) | 2.9 / 2.0 |
| filtered: 1 in 100 | 0.97 | 0.71 / 0.82 (0.973) | 0.50 / 0.88 (0.977) | 1.4 / 0.9 | 0.23 / 0.27 (0.971) | 3.1 / 3.1 |
| filtered: 1 in 100 | 0.98 | 0.95 / 1.08 (0.984) | 0.51 / 0.86 (0.980) | 1.8 / 1.3 | 0.28 / 0.32 (0.981) | 3.3 / 3.4 |
| filtered: 1 in 100 | 0.99 | 1.44 / 1.64 (0.990) | 0.65 / 0.88 (0.992) | 2.2 / 1.9 | 0.54 / 0.59 (0.990) | 2.7 / 2.8 |
| filtered: 1 in 1,000 | 0.95 | 0.20 / 0.24 (1.000) | 0.21 / 0.25 (0.995) | 0.9 / 1.0 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.20 / 0.24 (1.000) | 0.21 / 0.25 (0.995) | 0.9 / 1.0 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.20 / 0.24 (1.000) | 0.21 / 0.25 (0.995) | 0.9 / 1.0 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.20 / 0.24 (1.000) | 0.21 / 0.25 (0.995) | 0.9 / 1.0 |  |  |
| filtered: own subject | 0.95 | 0.73 / 0.94 (0.956) | 0.31 / 0.50 (0.964) | 2.3 / 1.9 | 0.24 / 0.34 (0.964) | 3.1 / 2.8 |
| filtered: own subject | 0.97 | 0.95 / 1.21 (0.970) | 0.37 / 0.60 (0.975) | 2.6 / 2.0 | 0.29 / 0.39 (0.977) | 3.3 / 3.1 |
| filtered: own subject | 0.98 | 1.40 / 1.78 (0.983) | 0.42 / 0.67 (0.982) | 3.3 / 2.7 | 0.34 / 0.44 (0.982) | 4.1 / 4.1 |
| filtered: own subject | 0.99 | 2.03 / 2.56 (0.990) | 0.58 / 0.91 (0.990) | 3.5 / 2.8 | 0.55 / 0.68 (0.990) | 3.7 / 3.7 |
| filtered: other subject | 0.95 | 4.10 / 4.76 (0.960) | 1.08 / 2.87 (0.953) | 3.8 / 1.7 | 0.75 / 0.84 (0.952) | 5.5 / 5.6 |
| filtered: other subject | 0.97 | 14.15 / 17.57 (0.986) | 1.74 / 3.56 (0.975) | 8.1 / 4.9 | 1.26 / 1.39 (0.971) | 11.3 / 12.7 |
| filtered: other subject | 0.98 | 14.15 / 17.57 (0.986) | 2.29 / 2.62 (0.982) | 6.2 / 6.7 | not reached |  |
| filtered: price below 300 of 1,000 | 0.95 | 1.07 / 1.29 (0.952) | 0.40 / 0.50 (0.965) | 2.7 / 2.6 |  |  |
| filtered: price below 300 of 1,000 | 0.97 | 1.79 / 2.14 (0.976) | 0.48 / 0.60 (0.976) | 3.8 / 3.6 |  |  |
| filtered: price below 300 of 1,000 | 0.98 | 2.54 / 3.05 (0.986) | 0.56 / 0.67 (0.980) | 4.5 / 4.5 |  |  |
| filtered: price below 300 of 1,000 | 0.99 | 3.22 / 3.86 (0.991) | 0.87 / 1.15 (0.990) | 3.7 / 3.4 |  |  |
| filtered: 1 in 10 and price below 300 | 0.95 | 2.97 / 3.53 (0.954) | 0.65 / 0.85 (0.956) | 4.6 / 4.2 |  |  |
| filtered: 1 in 10 and price below 300 | 0.97 | 7.47 / 9.90 (0.975) | 0.86 / 1.09 (0.972) | 8.7 / 9.1 |  |  |
| filtered: 1 in 10 and price below 300 | 0.98 | 18.41 / 23.36 (0.997) | 1.16 / 1.43 (0.981) | 15.8 / 16.3 |  |  |
| filtered: 1 in 10 and price below 300 | 0.99 | 18.41 / 23.36 (0.997) | 1.24 / 1.81 (0.990) | 14.9 / 12.9 |  |  |
| hybrid | 0.95 | 1.44 / 3.87 (0.970) | 0.37 / 1.56 (0.960) | 3.9 / 2.5 |  |  |
| hybrid | 0.97 | not reached | 0.47 / 1.71 (0.973) |  |  |  |
| hybrid: 1 in 10 | 0.95 | 2.76 / 6.11 (0.967) | 1.14 / 1.85 (0.973) | 2.4 / 3.3 | 0.64 / 1.92 (0.951) | 4.3 / 3.2 |
| hybrid: 1 in 10 | 0.97 | 19.21 / 27.67 (0.979) | 1.14 / 1.85 (0.973) | 16.9 / 14.9 | not reached |  |
| hybrid: own subject | 0.95 | 2.67 / 6.54 (0.970) | 0.82 / 1.93 (0.973) | 3.2 / 3.4 | 0.62 / 1.84 (0.966) | 4.3 / 3.6 |
| hybrid: own subject | 0.97 | 12.14 / 21.97 (0.980) | 0.82 / 1.93 (0.973) | 14.7 / 11.4 | 0.72 / 1.94 (0.975) | 16.9 / 11.3 |

*Not reached* means no setting we tried gets there. Efforts go up in steps, so an engine can land above the goal: Qdrant Edge's 0.997 with two filters and 0.986 on another subject come from ACORN, its only setting that gets that far there. Hybrid recall is the overlap with the exact nearest rows fused with the engine's own text ranking.

## 99,000 passages of Wikipedia

Two runs of nine rounds.

| Search | Recall | Qdrant Edge | SpikeDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.18 / 0.23 (0.962) | 0.09 / 0.13 (0.971) | 2.0 / 1.8 |  |  |
| vector | 0.97 | 0.19 / 0.25 (0.973) | 0.09 / 0.13 (0.971) | 2.1 / 1.9 |  |  |
| vector | 0.98 | 0.21 / 0.26 (0.981) | 0.10 / 0.14 (0.983) | 2.0 / 1.8 |  |  |
| vector | 0.99 | 0.25 / 0.31 (0.990) | 0.15 / 0.19 (0.991) | 1.7 / 1.6 |  |  |
| filtered: 1 in 2 | 0.95 | 0.37 / 0.51 (0.962) | 0.15 / 0.20 (0.980) | 2.4 / 2.5 |  |  |
| filtered: 1 in 2 | 0.97 | 0.42 / 0.55 (0.973) | 0.15 / 0.20 (0.980) | 2.7 / 2.7 |  |  |
| filtered: 1 in 2 | 0.98 | 0.49 / 0.64 (0.982) | 0.19 / 0.24 (0.988) | 2.5 / 2.6 |  |  |
| filtered: 1 in 2 | 0.99 | 0.68 / 0.89 (0.992) | 0.23 / 0.30 (0.992) | 2.9 / 2.9 |  |  |
| filtered: 1 in 10 | 0.95 | 0.27 / 0.35 (0.969) | 0.25 / 0.55 (0.983) | 1.1 / 0.6 | 0.13 / 0.18 (0.969) | 2.0 / 1.9 |
| filtered: 1 in 10 | 0.97 | 0.30 / 0.38 (0.978) | 0.25 / 0.55 (0.983) | 1.2 / 0.7 | 0.15 / 0.20 (0.979) | 2.0 / 1.9 |
| filtered: 1 in 10 | 0.98 | 0.36 / 0.45 (0.985) | 0.25 / 0.55 (0.983) | 1.4 / 0.8 | 0.16 / 0.21 (0.984) | 2.2 / 2.1 |
| filtered: 1 in 10 | 0.99 | 0.44 / 0.57 (0.992) | 0.37 / 0.54 (0.991) | 1.2 / 1.0 | 0.20 / 0.28 (0.990) | 2.2 / 2.1 |
| filtered: 1 in 100 | 0.95 | 0.22 / 0.26 (1.000) | 0.18 / 0.21 (0.996) | 1.2 / 1.2 | 0.12 / 0.21 (0.967) | 1.8 / 1.2 |
| filtered: 1 in 100 | 0.97 | 0.22 / 0.26 (1.000) | 0.18 / 0.21 (0.996) | 1.2 / 1.2 | 0.15 / 0.22 (0.988) | 1.4 / 1.2 |
| filtered: 1 in 100 | 0.98 | 0.22 / 0.26 (1.000) | 0.18 / 0.21 (0.996) | 1.2 / 1.2 | 0.15 / 0.22 (0.988) | 1.4 / 1.2 |
| filtered: 1 in 100 | 0.99 | 0.22 / 0.26 (1.000) | 0.18 / 0.21 (0.996) | 1.2 / 1.2 | 0.18 / 0.24 (0.996) | 1.2 / 1.1 |
| filtered: 1 in 1,000 | 0.95 | 0.15 / 0.18 (1.000) | 0.11 / 0.13 (0.996) | 1.5 / 1.4 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.15 / 0.18 (1.000) | 0.11 / 0.13 (0.996) | 1.5 / 1.4 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.15 / 0.18 (1.000) | 0.11 / 0.13 (0.996) | 1.5 / 1.4 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.15 / 0.18 (1.000) | 0.11 / 0.13 (0.996) | 1.5 / 1.4 |  |  |
| filtered: own subject | 0.95 | 0.24 / 0.32 (0.955) | 0.19 / 0.36 (0.981) | 1.3 / 0.9 | 0.14 / 0.18 (0.971) | 1.7 / 1.7 |
| filtered: own subject | 0.97 | 0.29 / 0.41 (0.976) | 0.19 / 0.36 (0.981) | 1.5 / 1.1 | 0.14 / 0.18 (0.971) | 2.1 / 2.2 |
| filtered: own subject | 0.98 | 0.34 / 0.49 (0.982) | 0.19 / 0.36 (0.981) | 1.8 / 1.4 | 0.14 / 0.18 (0.984) | 2.4 / 2.7 |
| filtered: own subject | 0.99 | 0.51 / 0.66 (0.991) | 0.30 / 0.50 (0.992) | 1.7 / 1.3 | 0.20 / 0.26 (0.991) | 2.6 / 2.5 |
| filtered: other subject | 0.95 | 0.67 / 0.83 (0.960) | 0.36 / 1.09 (0.959) | 1.8 / 0.8 | 0.22 / 0.44 (0.958) | 3.0 / 1.9 |
| filtered: other subject | 0.97 | 0.82 / 1.00 (0.975) | 0.44 / 1.22 (0.977) | 1.8 / 0.8 | 0.26 / 0.56 (0.971) | 3.1 / 1.8 |
| filtered: other subject | 0.98 | 0.93 / 1.15 (0.981) | 0.53 / 0.98 (0.990) | 1.8 / 1.2 | 0.34 / 0.53 (0.981) | 2.7 / 2.2 |
| filtered: other subject | 0.99 | 1.49 / 1.83 (0.992) | 0.53 / 0.98 (0.990) | 2.8 / 1.9 | 0.63 / 0.86 (0.991) | 2.3 / 2.1 |
| filtered: price below 300 of 1,000 | 0.95 | 0.29 / 0.40 (0.958) | 0.21 / 0.32 (0.982) | 1.4 / 1.3 |  |  |
| filtered: price below 300 of 1,000 | 0.97 | 0.37 / 0.49 (0.974) | 0.21 / 0.32 (0.982) | 1.8 / 1.5 |  |  |
| filtered: price below 300 of 1,000 | 0.98 | 0.40 / 0.49 (0.981) | 0.21 / 0.32 (0.982) | 1.9 / 1.5 |  |  |
| filtered: price below 300 of 1,000 | 0.99 | 0.53 / 0.63 (0.990) | 0.27 / 0.34 (0.991) | 2.0 / 1.8 |  |  |
| filtered: 1 in 10 and price below 300 | 0.95 | 0.76 / 0.89 (0.972) | 0.30 / 0.35 (0.995) | 2.6 / 2.6 |  |  |
| filtered: 1 in 10 and price below 300 | 0.97 | 0.76 / 0.89 (0.972) | 0.30 / 0.35 (0.995) | 2.6 / 2.6 |  |  |
| filtered: 1 in 10 and price below 300 | 0.98 | 0.77 / 0.88 (0.981) | 0.30 / 0.35 (0.995) | 2.6 / 2.5 |  |  |
| filtered: 1 in 10 and price below 300 | 0.99 | 0.91 / 1.53 (0.991) | 0.30 / 0.35 (0.995) | 3.1 / 4.4 |  |  |
| hybrid | 0.95 | 0.69 / 1.01 (0.953) | 0.25 / 0.49 (0.980) | 2.7 / 2.1 |  |  |
| hybrid | 0.97 | 0.75 / 1.08 (0.972) | 0.25 / 0.49 (0.980) | 2.9 / 2.2 |  |  |
| hybrid | 0.98 | 1.02 / 1.32 (0.989) | 0.33 / 0.61 (0.985) | 3.1 / 2.2 |  |  |
| hybrid: 1 in 10 | 0.95 | 0.84 / 1.32 (0.957) | 0.37 / 0.58 (0.969) | 2.3 / 2.3 | 0.25 / 0.44 (0.976) | 3.3 / 3.0 |
| hybrid: 1 in 10 | 0.97 | 0.87 / 1.36 (0.970) | 0.41 / 0.66 (0.975) | 2.1 / 2.1 | 0.25 / 0.44 (0.976) | 3.4 / 3.1 |
| hybrid: 1 in 10 | 0.98 | 1.15 / 1.65 (0.986) | not reached |  | 0.33 / 0.55 (0.981) | 3.4 / 3.0 |
| hybrid: own subject | 0.95 | 0.85 / 1.39 (0.959) | 0.51 / 0.69 (0.987) | 1.7 / 2.0 | 0.27 / 0.44 (0.986) | 3.1 / 3.2 |
| hybrid: own subject | 0.97 | 0.91 / 1.37 (0.977) | 0.51 / 0.69 (0.987) | 1.8 / 2.0 | 0.27 / 0.44 (0.986) | 3.3 / 3.1 |
| hybrid: own subject | 0.98 | 1.18 / 1.66 (0.990) | 0.51 / 0.69 (0.987) | 2.3 / 2.4 | 0.27 / 0.44 (0.986) | 4.3 / 3.8 |
| hybrid: own subject | 0.99 | 1.18 / 1.66 (0.990) | not reached |  | 0.37 / 0.56 (0.991) | 3.2 / 3.0 |

## 3,000,000 Cohere embeddings, 768 dimensions

The first 3,000,000 rows of `cohere_large_10m`, the data VectorDBBench uses: real embeddings that are harder to index than the Wikipedia ones, because one direction holds half of all the variance. Two runs of seven rounds. No text, so no hybrid search, and `filter_column` was not measured. Plain vector search ran at 2189916, whose code for it is the same.

| Search | Recall | Qdrant Edge | SpikeDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.69 / 0.84 (0.954) | 0.30 / 0.68 (0.952) | 2.3 / 1.2 |  |  |
| vector | 0.97 | 1.02 / 1.17 (0.974) | 0.50 / 0.67 (0.972) | 2.0 / 1.8 |  |  |
| vector | 0.98 | 1.82 / 2.03 (0.988) | 1.36 / 1.79 (0.984) | 1.3 / 1.1 |  |  |
| vector | 0.99 | 2.32 / 2.59 (0.992) | not reached |  |  |  |
| filtered: 1 in 10 | 0.95 | 2.10 / 3.07 (0.954) | 0.84 / 2.20 (0.950) | 2.5 / 1.4 |  |  |
| filtered: 1 in 10 | 0.97 | 2.64 / 3.99 (0.970) | 1.22 / 2.48 (0.970) | 2.2 / 1.6 |  |  |
| filtered: 1 in 10 | 0.98 | 3.76 / 5.49 (0.984) | 1.85 / 4.03 (0.981) | 2.0 / 1.4 |  |  |
| filtered: 1 in 10 | 0.99 | 24.27 / 31.92 (0.995) | not reached |  |  |  |
| filtered: own subject | 0.95 | 1.59 / 2.16 (0.953) | 0.66 / 1.46 (0.957) | 2.4 / 1.5 |  |  |
| filtered: own subject | 0.97 | 2.24 / 3.02 (0.971) | 0.93 / 1.77 (0.974) | 2.4 / 1.7 |  |  |
| filtered: own subject | 0.98 | 4.08 / 5.39 (0.986) | 1.28 / 2.63 (0.980) | 3.2 / 2.0 |  |  |
| filtered: other subject | 0.95 | not reached | 17.55 / 78.62 (0.978) |  |  |  |
| filtered: other subject | 0.97 | not reached | 17.55 / 78.62 (0.978) |  |  |  |
| filtered: 1 in 100 | 0.95 | 0.87 / 1.34 (0.955) | 1.25 / 3.49 (0.962) | 0.7 / 0.4 |  |  |
| filtered: 1 in 100 | 0.97 | 1.10 / 1.62 (0.971) | 1.42 / 1.59 (0.973) | 0.8 / 1.0 |  |  |
| filtered: 1 in 100 | 0.98 | 1.35 / 1.97 (0.981) | 1.64 / 2.24 (0.988) | 0.8 / 0.9 |  |  |
| filtered: 1 in 100 | 0.99 | 2.53 / 3.73 (0.990) | 1.75 / 2.42 (0.991) | 1.4 / 1.5 |  |  |
| filtered: 1 in 1,000 | 0.95 | 0.55 / 0.75 (1.000) | 0.59 / 0.71 (0.987) | 0.9 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.97 | 0.55 / 0.75 (1.000) | 0.59 / 0.71 (0.987) | 0.9 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.98 | 0.55 / 0.75 (1.000) | 0.59 / 0.71 (0.987) | 0.9 / 1.1 |  |  |
| filtered: 1 in 1,000 | 0.99 | 0.55 / 0.75 (1.000) | 0.61 / 0.71 (0.994) | 0.9 / 1.1 |  |  |

SpikeDB indexed after every million rows, because adding all three million before the first `optimize` ran out of memory on this 15 GB machine. Qdrant Edge needed 21 GB of free disk for its indexing.

*Other subject* is *not reached* by Qdrant Edge even with settings beyond those of the other tests, on 200 queries: 87% in 17 ms at effort 2,048, and 92% in 102 ms with ACORN at effort 1,024.

The same rows with f16 vectors in SpikeDB (at b17de2b, where plain search is the same), again next to Qdrant Edge:

| Search | Recall | Qdrant Edge | SpikeDB | Lead | With `filter_column` | Lead |
| --- | --- | --- | --- | --- | --- | --- |
| vector | 0.95 | 0.72 / 0.88 (0.954) | 0.55 / 0.97 (0.956) | 1.3 / 0.9 |  |  |
| vector | 0.97 | 1.05 / 1.30 (0.974) | 0.82 / 1.28 (0.971) | 1.3 / 1.0 |  |  |
| vector | 0.98 | 1.84 / 2.10 (0.988) | 1.23 / 1.69 (0.981) | 1.5 / 1.2 |  |  |
| vector | 0.99 | 2.37 / 2.64 (0.992) | 2.23 / 2.93 (0.990) | 1.1 / 0.9 |  |  |

## Searches a second

Measured at 2fbf5d9. Median of three rounds with threads, of two with processes at 999,000 rows, at 97% recall or a little above for vector search. Hybrid search runs at 95% recall for SpikeDB and 94% for Qdrant Edge. At 999,000 rows the four copies Qdrant Edge needs fill this machine's memory, which slows it down.

999,000 rows:

| Search | | SpikeDB | Qdrant Edge | Lead | SpikeDB p99 (ms) | Qdrant Edge p99 | SpikeDB memory (GB) | Qdrant Edge memory |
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

| Search | | SpikeDB | Qdrant Edge | Lead | SpikeDB p99 (ms) | Qdrant Edge p99 | SpikeDB memory (GB) | Qdrant Edge memory |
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

Only one process can open a Qdrant Edge shard, so four processes there means four copies of the table. SpikeDB's processes share one.

## Adding rows

Into an empty table, 768 dimensions with text and labels, median of three rounds. Measured at 2fbf5d9. SpikeDB makes every call durable before it returns. Qdrant Edge does that only with a flush, so that column is the like-for-like one.

| Rows a call | SpikeDB (rows/s) | Qdrant Edge, no flush | Qdrant Edge, flush every call | First search after: SpikeDB (ms) | Qdrant Edge | Later searches, p50: SpikeDB | Qdrant Edge |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1,332 | 8,316 | 119 | 0.5 | 0.8 | 0.24 | 0.21 |
| 100 | 55,597 | 8,225 | 4,345 | 20.5 | 4.5 | 0.52 | 1.52 |
| 1,000 | 136,295 | 7,955 | 6,662 | 38.0 | 11.8 | 0.82 | 2.85 |
| 10,000 | 107,868 | 8,167 | 7,555 | 38.9 | 8.5 | 0.73 | 2.83 |

The searches come right after the adding, before any indexing.

## Building, memory and disk

| Rows | Engine | Adding (s) | Indexing (s) | Peak memory of its own (GB) | Disk (GB) | Without old versions |
| --- | --- | --- | --- | --- | --- | --- |
| 99,000 | SpikeDB | 1 | 17 | 1.1 | 0.55 | 0.18 |
| 99,000 | SpikeDB, `filter_column` | 1 | 21 | 1.1 | 0.56 | 0.19 |
| 99,000 | Qdrant Edge | 14 | 21 | 0.8 | 0.96 | 0.96 |
| 999,000 | SpikeDB | 11 | 210 | 7.6 | 5.43 | 1.75 |
| 999,000 | SpikeDB, `filter_column` | 11 | 282 | 7.8 | 5.49 | 1.81 |
| 999,000 | Qdrant Edge | 172 | 360 | 5.8 | 5.81 | 5.81 |
| 3,000,000 | SpikeDB | 29 | 1472 | 10.3 | 8.54 | 3.25 |
| 3,000,000 | SpikeDB f16 | 24 | 1550 | 11.5 | 7.11 | 5.55 |
| 3,000,000 | Qdrant Edge | 474 | 944 | 6.7 | 12.82 | 12.82 |

- Peak memory leaves out mapped files, which the system can drop. *Without old versions* is after `cleanup_old_versions`. Otherwise a table keeps old versions for 7 days.
- At 3,000,000 rows Qdrant Edge's adding time comes from an earlier run the same day, and its indexing was started again after a first try ran out of disk, so it may be a little low. In that earlier run it took 1,146 s.
- Qdrant Edge's peak at 999,000 rows was 3.4 GB in one build and 5.8 in another.
- Opening, first result and memory while searching are in [wiki-1m](wiki-1m.md) and [wiki-100k](wiki-100k.md), measured at 2fbf5d9, which also have LanceDB and USearch. SpikeDB's tables here were built at b17de2b (3,000,000 rows), 2189916 (999,000) and 46fecd9 (99,000), which build the same way.

## What this does not show

- One machine, without AVX-512, and only Linux.
- Qdrant's server was not measured, only its embedded version.
- Only the top 10, and only 768 dimensions.
- Wikipedia hides failures that harder data shows. Until PR 110, SpikeDB found 41% of the right rows on the Cohere vectors at effort 64, where it found 95% on Wikipedia. Tables built before it need `create_index()` again.

## Again on 30 December 2026

The 999,000 rows once more, at a87e74b, after branches, S3 and the hardening of the whole code were added. One run of seven rounds on another machine of the same kind (Intel Xeon at 2.3 GHz), with tables built at that commit, and `filter_column` not measured. The results above hold: compare the leads, not the times. Searches by main at b87a952, before the hardening, took the same time within the noise.

| Search | Recall | Qdrant Edge | SpikeDB | Lead |
| --- | --- | --- | --- | --- |
| vector | 0.95 | 0.38 / 0.50 (0.958) | 0.18 / 0.26 (0.962) | 2.1 / 1.9 |
| vector | 0.97 | 0.47 / 0.58 (0.972) | 0.23 / 0.33 (0.974) | 2.1 / 1.8 |
| vector | 0.98 | 0.58 / 0.71 (0.980) | 0.24 / 0.36 (0.982) | 2.4 / 2.0 |
| vector | 0.99 | 0.81 / 0.95 (0.990) | 0.41 / 0.59 (0.991) | 1.9 / 1.6 |
| filtered: 1 in 2 | 0.95 | 1.25 / 1.60 (0.956) | 0.22 / 0.31 (0.965) | 5.7 / 5.2 |
| filtered: 1 in 2 | 0.97 | 1.66 / 2.13 (0.971) | 0.25 / 0.34 (0.975) | 6.6 / 6.2 |
| filtered: 1 in 2 | 0.98 | 2.42 / 3.08 (0.981) | 0.28 / 0.38 (0.980) | 8.6 / 8.2 |
| filtered: 1 in 2 | 0.99 | 4.41 / 5.52 (0.991) | 0.53 / 0.65 (0.991) | 8.3 / 8.5 |
| filtered: 1 in 10 | 0.95 | 0.79 / 0.95 (0.952) | 0.43 / 0.57 (0.971) | 1.8 / 1.7 |
| filtered: 1 in 10 | 0.97 | 1.06 / 1.27 (0.972) | 0.43 / 0.57 (0.971) | 2.5 / 2.2 |
| filtered: 1 in 10 | 0.98 | 1.55 / 1.85 (0.984) | 0.61 / 0.77 (0.982) | 2.5 / 2.4 |
| filtered: 1 in 10 | 0.99 | 2.73 / 3.34 (0.992) | 1.05 / 1.30 (0.990) | 2.6 / 2.6 |
| filtered: 1 in 100 | 0.95 | 0.62 / 0.73 (0.956) | 0.47 / 0.53 (0.954) | 1.3 / 1.4 |
| filtered: 1 in 100 | 0.97 | 0.80 / 0.93 (0.974) | 0.49 / 0.83 (0.973) | 1.7 / 1.1 |
| filtered: 1 in 100 | 0.98 | 0.97 / 1.11 (0.981) | 0.53 / 0.86 (0.980) | 1.8 / 1.3 |
| filtered: 1 in 100 | 0.99 | 1.54 / 1.75 (0.991) | 0.65 / 0.97 (0.990) | 2.4 / 1.8 |
| filtered: own subject | 0.95 | 0.83 / 1.13 (0.955) | 0.33 / 0.54 (0.964) | 2.5 / 2.1 |
| filtered: own subject | 0.97 | 1.07 / 1.46 (0.972) | 0.38 / 0.67 (0.973) | 2.8 / 2.2 |
| filtered: own subject | 0.98 | 1.57 / 2.35 (0.984) | 0.43 / 0.68 (0.980) | 3.6 / 3.5 |
| filtered: own subject | 0.99 | 2.30 / 3.32 (0.990) | 0.70 / 1.11 (0.991) | 3.3 / 3.0 |
| filtered: other subject | 0.95 | 4.73 / 5.52 (0.961) | 1.13 / 3.60 (0.952) | 4.2 / 1.5 |
| filtered: other subject | 0.97 | 17.02 / 22.50 (0.985) | 1.78 / 3.59 (0.972) | 9.6 / 6.3 |
| filtered: other subject | 0.98 | 17.02 / 22.50 (0.985) | 3.21 / 6.99 (0.984) | 5.3 / 3.2 |
| hybrid | 0.95 | 1.30 / 3.62 (0.970) | 0.36 / 1.31 (0.962) | 3.6 / 2.8 |
| hybrid | 0.97 | not reached | 0.45 / 1.44 (0.974) |  |
| hybrid: 1 in 10 | 0.95 | 2.13 / 4.61 (0.969) | 1.01 / 1.27 (0.972) | 2.1 / 3.6 |
| hybrid: 1 in 10 | 0.97 | 17.80 / 24.18 (0.979) | 1.01 / 1.27 (0.972) | 17.6 / 19.1 |
