# artery.format

Defines the on-disk bytes of ArteryDB segment containers, vector row layouts, and log frames, all
decoded and validated from borrowed byte slices. This package does no I/O and depends only on
`artery.core`; `artery.storage` owns files, while kernels and indexes interpret these layouts.

## Entry points

- `package.blood` — declares `artery.format` and its dependency on `artery.core`.
- `segment.blood` — `Segment` header/section table, `SectionKind` tags, plan/encode/open/verify,
  and in-memory `encode_segment`.
- `vectors.blood` — 64-byte `VectorHeader`, `row_stride`, encoding/metric validation, and vector
  row layout.
- `frame.blood` — 24-byte log `Frame` format, checksums, push/begin/finish, and non-trapping
  `read_frame`.

## Tests

- `format_tests.blood` covers segment/frame round-trips, bit-flip and truncation detection, old
  segment versions, vector headers, and stride rules.
- Run with `blood test pkg/format/`.

## Gates

- `just check` — full `blood check`, lint, tests, and builds.

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries) and
[docs/format.md](../../docs/format.md)
