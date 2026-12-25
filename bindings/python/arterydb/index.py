"""LanceDB's index configurations, for `table.create_index("column", config=...)`.

ArteryDB has one kind of index for each kind of column: a graph for vectors, BM25 for strings, and
a value index for filters. So of a vector configuration only `distance_type` counts, and of the others
nothing does. The settings that tune LanceDB's own index types are accepted and do nothing.
"""

import warnings
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class IndexStatistics:
    """Statistics about an index, as `Table.index_stats` reports it."""

    num_indexed_rows: int
    num_unindexed_rows: int
    index_type: str
    distance_type: str | None = None
    num_indices: int = 1

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


@dataclass(frozen=True)
class IndexConfig:
    """One index, as `Table.list_indices` reports it."""

    name: str
    index_type: str
    columns: list[str]
    num_indexed_rows: int | None = None
    num_unindexed_rows: int | None = None
    num_segments: int | None = None


@dataclass
class _Vector:
    distance_type: str = "l2"
    num_partitions: int | None = None
    num_sub_vectors: int | None = None
    num_bits: int = 8
    max_iterations: int = 50
    sample_rate: int = 256
    m: int = 20
    ef_construction: int = 300
    target_partition_size: int | None = None
    accelerator: str | None = None


class IvfFlat(_Vector):
    pass


class IvfSq(_Vector):
    pass


class IvfPq(_Vector):
    pass


class IvfRq(_Vector):
    pass


class IvfHnswFlat(_Vector):
    pass


class IvfHnswPq(_Vector):
    pass


class IvfHnswSq(_Vector):
    pass


HnswFlat, HnswPq, HnswSq = IvfHnswFlat, IvfHnswPq, IvfHnswSq


class BTree:
    pass


class Bitmap:
    pass


class LabelList:
    pass


@dataclass
class FTS:
    """Text settings: the arguments of `Table.create_fts_index`, which says what they do."""

    with_position: bool = False
    base_tokenizer: str = "simple"
    language: str = "English"
    max_token_length: int | None = 40
    lower_case: bool = True
    stem: bool | None = None
    remove_stop_words: bool | None = None
    custom_stop_words: list[str] | None = None
    ascii_folding: bool = True
    ngram_min_length: int = 3
    ngram_max_length: int = 3
    prefix_only: bool = False
    analyzer: str | None = None
    split_identifiers: bool | None = None
    split_on_numerics: bool | None = None
    preserve_original: bool | None = None
    index_operators: bool | None = None


# LanceDB's tokenizers, as the engine names them.
_WORDS = {
    "simple": "letters", "whitespace": "spaces", "raw": "whole", "ngram": "grams", "code": "code",
    "icu": "icu", "icu/split": "icu_split",
}


def text_rules(
    tokenizer: str,
    language: str,
    max_token_length: int | None,
    *,
    lower_case: bool,
    stem: bool | None,
    remove_stop_words: bool | None,
    custom_stop_words: list[str] | None,
    with_position: bool,
    ascii_folding: bool,
    ngram_min_length: int,
    ngram_max_length: int,
    prefix_only: bool,
    analyzer: str | None,
    split_identifiers: bool | None,
    split_on_numerics: bool | None,
    preserve_original: bool | None,
    index_operators: bool | None,
) -> dict[str, Any]:
    """The arguments of `Table.create_fts_index` as the engine takes them."""
    if analyzer not in (None, "text", "code"):
        raise ValueError(f"unknown analyzer {analyzer!r}, expected 'text' or 'code'")
    if analyzer == "code" and tokenizer == "simple":
        tokenizer = "code"
    if analyzer is not None and (analyzer == "code") != (tokenizer == "code"):
        raise ValueError(f"analyzer={analyzer!r} does not go with base_tokenizer={tokenizer!r}")
    words = _WORDS.get(tokenizer)
    if words is None:
        warnings.warn(f"ArteryDB has no {tokenizer!r} tokenizer, so it splits text into words", stacklevel=3)
        words = "letters"
    plain = words in ("grams", "code")
    rules = {
        "words": words,
        "language": language.lower(),
        "lower_case": lower_case,
        "stem": not plain if stem is None else stem,
        "drop_stop_words": not plain if remove_stop_words is None else remove_stop_words,
        "stop_words": custom_stop_words,
        "positions": with_position,
        "fold_accents": ascii_folding,
        # The engine's 0 means any length. LanceDB keeps words shorter than the limit, so with 0 none.
        "max_len": 0 if max_token_length is None or max_token_length > 65535 else max(max_token_length, 1),
    }
    if words == "grams":
        rules |= {"min_gram": ngram_min_length, "max_gram": ngram_max_length, "prefix_only": prefix_only}
    names = {
        "split_names": split_identifiers,
        "split_digits": split_on_numerics,
        "keep_whole": preserve_original,
        "operators": index_operators,
    }
    if words == "code":
        rules |= {name: on for name, on in names.items() if on is not None}
    elif any(names.values()):
        raise ValueError(
            "split_identifiers, split_on_numerics, preserve_original and index_operators require analyzer='code'"
        )
    return rules
