"""LanceDB's index configurations, for `table.create_index("column", config=...)`.

ArteryDB has one kind of index for each kind of column: a graph for vectors, BM25 for strings, and
a value index for filters. So of a vector configuration only `distance_type` counts, and of the others
nothing does. The settings that tune LanceDB's own index types are accepted and do nothing.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class IndexConfig:
    """One index, as `Table.list_indices` reports it."""

    name: str
    index_type: str
    columns: list[str]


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
    ascii_folding: bool = True
