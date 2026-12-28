# artery.graph

Pure HNSW and Vamana graph index: builds the `Graph` section and searches it
over document numbers and distances only. It does no I/O; searches take
`artery.core.Scorer` and `DocSet` values and are tested against
`artery.core.flat_search`.

## Entry points

- `graph.blood`: `search` and `search_coarse`, including filtered walks and
  the scan fallback when scoring passing documents is cheaper.
- `beam.blood`: reusable `Scratch` working memory and batched scoring.
- `build.blood`: `build`, `build_coarse` and `build_grouped`, plus
  `Layout` (`Hnsw`, `Vamana`) and `BuildOptions`.
- `section.blood`: borrowed `Graph` view, header validation and reading
  layers and neighbor rows from a section.
- `explore.blood`: `Explorer`, a compatible walk that reports section ranges
  to fetch before a search.
- `graph_tests.blood`: recall, filtering, groups, determinism and damage tests.

## Tests

`blood test pkg/graph/`

## Gates

`just check`.

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries).
