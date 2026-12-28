# artery.vector

Pure vector encoding, rotation, rounding, short codes, and query scoring against borrowed stored rows. It does no I/O and depends only on `artery.core`, `artery.format`, and `artery.kernel`; approximate codes nominate candidates that are always rescored exactly.

## Entry points

- `vector.blood`: `Encoded` builder (`new`, `push`, `push_row`, `encode`), borrowed `Vectors` view (`open`, `row`, `places`, `decode`, `decode_turned`), and `QueryScorer` with `Vectors.query` implementing `Scorer` and `Points`.
- `turn.blood`: fixed deterministic rotation (`turn`, `unturn`) for `I8` rows.
- `rounding.blood`: error-compensating `I8` rounding (`Rounding.new`, `push_rounded`, `append`, `empty_like`).
- `codes.blood`: short candidate codes (`codes_help`, `CodeMaker`, `encode_codes`, `Codes.open`, `Codes.query`, `query_turned`, `query_row`, `place`, `CodeScorer`).
- `vector_tests.blood`, `codes_tests.blood`, `rounding_tests.blood`, `turn_tests.blood`: encoding and metric scoring, code recall, rounding, and rotation-format tests.
- `vector_bench.blood`: encoding and scoring benchmarks.
- `package.blood`: manifest, no capabilities.

## Tests

`blood test pkg/vector/`

Scoring agrees across `dist`, `dist_many`, `dist_between`, and `dist_from`, and code estimates are validated only as ranking candidates before exact scoring. Benchmarks run with `blood bench pkg/vector/`.

## Gates

`just check`

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
