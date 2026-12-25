"""LanceDB's full-text queries, for `table.search(MatchQuery("puppy", "text", fuzziness=1))`."""

import math
from dataclasses import KW_ONLY, dataclass
from enum import Enum
from typing import Any


class FullTextOperator(str, Enum):
    AND = "AND"
    OR = "OR"


class Occur(str, Enum):
    SHOULD = "SHOULD"
    MUST = "MUST"
    MUST_NOT = "MUST_NOT"


class FullTextQuery:
    """What to look for in text. `a & b` finds rows that both find, and `a | b` rows that either does."""

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        """The query as `docs/abi.md` has it. `columns` are for the parts that name none."""
        raise NotImplementedError

    def __and__(self, other: "FullTextQuery") -> "FullTextQuery":
        return BooleanQuery([(Occur.MUST, self), (Occur.MUST, other)])

    def __or__(self, other: "FullTextQuery") -> "FullTextQuery":
        return BooleanQuery([(Occur.SHOULD, self), (Occur.SHOULD, other)])


def _in_columns(query: dict[str, Any], column: str | None, columns: list[str]) -> dict[str, Any]:
    names = columns if column is None else [column]
    if len(names) > 1:
        return {"best_of": [{**query, "column": name} for name in names]}
    return {**query, "column": names[0]} if names else query


@dataclass
class MatchQuery(FullTextQuery):
    """Rows with any word of `query`, or with all of them if `operator` is `AND`.

    `fuzziness` is how many characters of a word may differ. LanceDB 0.42.1 takes `None` for 0, whatever its
    documentation says, and so does this. With more than 0 the words of `query` are not lower-cased or turned
    into stems first, also as in LanceDB, so "running" is then far from what a column that stems has: "run".
    `prefix_length` characters at the start have to be the same, and `max_expansions` is the most words
    that are looked for instead, the first by the alphabet. `boost` multiplies the scores.
    """

    query: str
    column: str | None = None
    _: KW_ONLY
    boost: float = 1.0
    fuzziness: int | None = 0
    max_expansions: int = 50
    operator: FullTextOperator = FullTextOperator.OR
    prefix_length: int = 0

    def __post_init__(self) -> None:
        self.operator = FullTextOperator(self.operator)

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        query = {
            "match": self.query,
            "boost": self.boost,
            "fuzziness": self.fuzziness or 0,
            "max_expansions": self.max_expansions,
            "operator": self.operator.value.lower(),
            "prefix_length": self.prefix_length,
        }
        return _in_columns(query, self.column, columns)


@dataclass
class PhraseQuery(FullTextQuery):
    """Rows where the words of `query` follow each other, each with up to `slop` words more before it.

    The column has to be indexed with `with_position=True`.
    """

    query: str
    column: str | None = None
    _: KW_ONLY
    slop: int = 0

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        return _in_columns({"phrase": self.query, "slop": self.slop}, self.column, columns)


@dataclass
class BoostQuery(FullTextQuery):
    """The rows of `positive`, whose scores go down by `negative_boost` times what `negative` gives them."""

    positive: FullTextQuery
    negative: FullTextQuery
    _: KW_ONLY
    negative_boost: float = 0.5

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        return {
            "positive": self.positive._to_engine(columns),
            "negative": self.negative._to_engine(columns),
            "negative_boost": self.negative_boost,
        }


@dataclass
class MultiMatchQuery(FullTextQuery):
    """A [MatchQuery] in each of `columns`. A row gets the score of its best column."""

    query: str
    columns: list[str]
    _: KW_ONLY
    boosts: list[float] | None = None
    operator: FullTextOperator = FullTextOperator.OR

    def __post_init__(self) -> None:
        self.operator = FullTextOperator(self.operator)
        if self.boosts is not None and len(self.boosts) != len(self.columns):
            raise ValueError("boosts needs one number for each column")

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        boosts = self.boosts or [1.0] * len(self.columns)
        parts = [
            MatchQuery(self.query, column, boost=boost, operator=self.operator)
            for column, boost in zip(self.columns, boosts)
        ]
        return {"best_of": [part._to_engine([]) for part in parts]}


@dataclass
class CombinedFieldsQuery(FullTextQuery):
    """Combined-fields (BM25F) query that blends term statistics across `columns`.

    Every listed column must share the same tokenizer configuration, and every boost must be at least 1.
    """

    query: str
    columns: list[str]
    _: KW_ONLY
    boosts: list[float] | None = None
    operator: FullTextOperator = FullTextOperator.OR

    def __post_init__(self) -> None:
        self.operator = FullTextOperator(self.operator)
        if not self.columns:
            raise ValueError("Cannot create CombinedFieldsQuery with no columns")
        if self.boosts is not None:
            if len(self.boosts) != len(self.columns):
                raise ValueError(
                    f"The number of boosts ({len(self.boosts)}) must match the number of columns ({len(self.columns)})"
                )
            for col, boost in zip(self.columns, self.boosts):
                if isinstance(boost, bool) or not math.isfinite(boost) or boost < 1.0:
                    raise ValueError(
                        f"combined_fields boost for column {col!r} must be a finite value >= 1, got {boost}"
                    )

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "combined": self.query,
            "columns": list(self.columns),
            "operator": self.operator.value.lower(),
        }
        if self.boosts is not None:
            out["boosts"] = [float(b) for b in self.boosts]
        return out


@dataclass
class BooleanQuery(FullTextQuery):
    """Rows that every `MUST` finds, or without one any `SHOULD`, and no `MUST_NOT`.

    The scores of the first two are added up.
    """

    queries: list[tuple[Occur, FullTextQuery]]

    def _to_engine(self, columns: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {"must": [], "should": [], "must_not": []}
        for occur, query in self.queries:
            out[Occur(occur).value.lower()].append(query._to_engine(columns))
        return out


def engine_text(query: "str | FullTextQuery", columns: list[str], operator: FullTextOperator | None, phrase: bool) -> Any:
    """What a query's `"text"` is for the engine."""
    if isinstance(query, FullTextQuery):
        if phrase and not isinstance(query, PhraseQuery):
            raise TypeError(f"phrase_query() requires a string or PhraseQuery, got {type(query).__name__}")
        return query._to_engine(columns)
    quoted = query.startswith('"') and query.endswith('"')
    if phrase and not quoted:
        query = f'"{query}"'
    if len(columns) < 2 and operator is None:
        return query  # The engine takes one in quotes for a phrase.
    if (phrase or quoted) and len(query) > 1:
        return PhraseQuery(query[1:-1])._to_engine(columns)
    return MatchQuery(query, operator=operator or FullTextOperator.OR)._to_engine(columns)
