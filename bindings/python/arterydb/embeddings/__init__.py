"""Embedding functions and registry, matching `lancedb.embeddings`."""

from . import builtins as _builtins  # noqa: F401 - registers lazy built-in adapters
from .base import EmbeddingFunction, EmbeddingFunctionConfig, TextEmbeddingFunction
from .registry import EmbeddingFunctionRegistry, get_registry, register

__all__ = [
    "EmbeddingFunction",
    "EmbeddingFunctionConfig",
    "EmbeddingFunctionRegistry",
    "TextEmbeddingFunction",
    "get_registry",
    "register",
]
