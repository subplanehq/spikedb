"""Base classes for embedding functions, matching `lancedb.embeddings.base`."""

from abc import ABC, abstractmethod
import copy
from typing import Any

import pyarrow as pa
from pydantic import BaseModel, Field, PrivateAttr


class EmbeddingFunction(BaseModel, ABC):
    """Base class for embedding functions attached to vector columns."""

    max_retries: int = 7
    _ndims: int = PrivateAttr()
    _original_args: dict[str, Any] = PrivateAttr()

    @classmethod
    def create(cls, **kwargs: Any):
        """Construct an embedding function and record its raw arguments for table metadata."""
        resolved_kwargs = cls._resolve_variables(kwargs)
        instance = cls(**resolved_kwargs)
        instance._original_args = dict(kwargs)
        return instance

    @classmethod
    def _resolve_variables(cls, args: dict[str, Any]) -> dict[str, Any]:
        from .registry import EmbeddingFunctionRegistry

        new_args = copy.deepcopy(args)
        registry = EmbeddingFunctionRegistry.get_instance()
        sensitive_keys = cls.sensitive_keys()
        for key, value in new_args.items():
            if isinstance(value, str) and not value.startswith("$var:") and key in sensitive_keys:
                raise ValueError(
                    f"Sensitive key '{key}' cannot be set to a hardcoded value. "
                    "Use $var: to set sensitive keys to variables."
                )
            if isinstance(value, str) and value.startswith("$var:"):
                parts = value[5:].split(":", maxsplit=1)
                if len(parts) == 1:
                    try:
                        new_args[key] = registry.get_var(parts[0])
                    except KeyError as err:
                        raise ValueError(f"Variable '{parts[0]}' not found in registry") from err
                else:
                    var_name, default = parts
                    try:
                        new_args[key] = registry.get_var(var_name)
                    except KeyError:
                        new_args[key] = default
        return new_args

    @staticmethod
    def sensitive_keys() -> list[str]:
        """Config keys that must use `$var:` instead of hardcoded values."""
        return []

    @abstractmethod
    def compute_query_embeddings(self, *args: Any, **kwargs: Any) -> list[Any]:
        """Compute embeddings for a search query."""

    @abstractmethod
    def compute_source_embeddings(self, *args: Any, **kwargs: Any) -> list[Any]:
        """Compute embeddings for source column values being inserted."""

    def compute_query_embeddings_with_retry(self, *args: Any, **kwargs: Any) -> list[Any]:
        """Compute query embeddings."""
        return self.compute_query_embeddings(*args, **kwargs)

    def compute_source_embeddings_with_retry(self, *args: Any, **kwargs: Any) -> list[Any]:
        """Compute source embeddings."""
        return self.compute_source_embeddings(*args, **kwargs)

    def sanitize_input(self, texts: Any) -> Any:
        """Convert a single string or Arrow array into a list of values."""
        if isinstance(texts, str):
            return [texts]
        if isinstance(texts, pa.Array):
            return texts.to_pylist()
        if isinstance(texts, pa.ChunkedArray):
            return texts.combine_chunks().to_pylist()
        return texts

    def safe_model_dump(self) -> dict[str, Any]:
        """Return the unexpanded arguments passed to `create()`."""
        if not hasattr(self, "_original_args"):
            raise ValueError("EmbeddingFunction was not created with EmbeddingFunction.create()")
        return self._original_args

    @abstractmethod
    def ndims(self) -> int:
        """Return the vector dimensionality."""

    def SourceField(self, **kwargs: Any) -> Any:
        """Annotate a `LanceModel` field as the input column for this embedding function."""
        json_schema_extra = dict(kwargs.pop("json_schema_extra", None) or {})
        json_schema_extra["source_column_for"] = self
        return Field(json_schema_extra=json_schema_extra, **kwargs)

    def VectorField(self, **kwargs: Any) -> Any:
        """Annotate a `LanceModel` field as the auto-embedded vector column.

        Defaults to `None` when no default is given so models can be constructed before embedding.
        """
        json_schema_extra = dict(kwargs.pop("json_schema_extra", None) or {})
        json_schema_extra["vector_column_for"] = self
        if "default" not in kwargs and "default_factory" not in kwargs:
            kwargs["default"] = None
        return Field(json_schema_extra=json_schema_extra, **kwargs)

    def __eq__(self, other: object) -> bool:
        if not hasattr(other, "__dict__"):
            return False
        return vars(self) == vars(other)


class EmbeddingFunctionConfig(BaseModel):
    """Links a vector column and source column to an `EmbeddingFunction`."""

    vector_column: str
    source_column: str
    function: EmbeddingFunction


class TextEmbeddingFunction(EmbeddingFunction):
    """Base class for text embedding functions."""

    def compute_query_embeddings(self, query: str, *args: Any, **kwargs: Any) -> list[Any]:
        return self.compute_source_embeddings(query, *args, **kwargs)

    def compute_source_embeddings(self, texts: Any, *args: Any, **kwargs: Any) -> list[Any]:
        texts = self.sanitize_input(texts)
        return self.generate_embeddings(texts)

    @abstractmethod
    def generate_embeddings(self, texts: Any, *args: Any, **kwargs: Any) -> list[Any]:
        """Generate one embedding per input text."""
