"""How a hybrid search merges its two rankings. Both run inside the library."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RRFReranker:
    """Reciprocal rank fusion: each ranking adds `1 / (K + rank)`."""

    K: int = 60
    return_score: str = "relevance"

    def __post_init__(self):
        if self.return_score != "relevance":
            raise NotImplementedError("a hybrid search returns its relevance score only")
        if self.K <= 0:
            raise ValueError("K must be greater than 0")

    def _fusion(self) -> dict:
        return {"rrf": {"k": self.K}}


@dataclass(frozen=True)
class LinearCombinationReranker:
    """`weight * vector + (1 - weight) * text`, each scaled to 0..1 first."""

    weight: float = 0.7

    def __post_init__(self):
        if not 0 <= self.weight <= 1:
            raise ValueError("weight must be between 0 and 1")

    def _fusion(self) -> dict:
        return {"linear": {"weight": self.weight}}
