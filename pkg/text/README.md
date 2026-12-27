# artery.text

Pure tokenizer, BM25 inverted index and block-max search over text columns.
It does no I/O, and it includes the Snowball stemmers under the BSD license.

## Entry points

- `text.blood`: `Index`, `Encoded`, `Bm25`, `Stats`, `Index.open` and
  `Index.add_stats`.
- `tokenize.blood`: `tokenize` and `tokenize_at`, text limits and rule checks.
- `letters.blood` and `fold.blood`: Unicode letter/case tables and accent
  folding.
- `stem.blood`, `languages.blood` and `snowball.blood`: the English stemmer,
  Snowball programs and data for other languages, and their bytecode VM.
- `icu.blood`: ICU word segmentation support and `ICU_DATA` validation.
- `build.blood` and `terms.blood`: encoding terms, postings and norms
  sections, and the block-compressed term dictionary.
- `search.blood`, `matches.blood` and `fuzzy.blood`: block-max BM25 search,
  positional matches and near-term lookup.
- `norms.blood`, `pack.blood` and `small_lz4.blood`: length quantization, bit
  packing and the WebAssembly LZ4 fallback.
- `*_tests.blood`: tokenizer, stemmer, ICU, search-equivalence and codec tests.

## Tests

`blood test pkg/text/`

## Gates

`just check`.

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries).
