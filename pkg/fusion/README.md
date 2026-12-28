# artery.fusion

`artery.fusion` merges vector-distance and text-score best-first lists into one fused ranking using RRF or weighted linear scaling, optionally preserving each leg's raw score. It is pure and performs no I/O; it depends only on `artery.core` types such as `RowId`, `Scored`, `Fusion`, `TopK`, and `Error`.

## Entry points

- `fusion.blood` — public API: `Fused` (`row`, fused `score`, optional `distance` and `text_score`), `fuse`, and `fuse_all`; validates RRF `k` and linear `weight`.
- `package.blood` — package manifest: pure package with zero capabilities, depends only on `artery.core`.
- `fusion_tests.blood` — unit tests for RRF, linear scaling, ties, NaN/infinity handling, duplicate rows, invalid settings, and raw-score preservation.
- `fusion_bench.blood` — benchmark for fusing two 100-row lists.

Internally, `fusion.blood` deduplicates rows with a `Totals` hash table (first occurrence wins), computes per-list RRF or min/max-normalized linear contributions, and selects the best `limit` rows with `TopK`.

## Tests

```sh
blood test pkg/fusion/
```

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
