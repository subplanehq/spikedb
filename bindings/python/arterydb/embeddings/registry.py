"""Registry for embedding functions, matching `lancedb.embeddings.registry`."""

import json
from collections.abc import Mapping
from typing import Any

from .base import EmbeddingFunction, EmbeddingFunctionConfig


class EmbeddingFunctionRegistry:
    """Singleton registry mapping names to `EmbeddingFunction` subclasses."""

    @classmethod
    def get_instance(cls) -> "EmbeddingFunctionRegistry":
        return __REGISTRY__

    def __init__(self) -> None:
        self._functions: dict[str, type[EmbeddingFunction]] = {}
        self._variables: dict[str, str] = {}

    def register(self, alias: str | None = None):
        """Decorator registering an `EmbeddingFunction` subclass under `alias` (or its class name)."""

        def decorator(cls: type[EmbeddingFunction]) -> type[EmbeddingFunction]:
            if not issubclass(cls, EmbeddingFunction):
                raise TypeError("Must be a subclass of EmbeddingFunction")
            key = alias or cls.__name__
            if key in self._functions and (not alias or self._functions[key] is not cls):
                raise KeyError(f"{key} was already registered")
            self._functions[key] = cls
            cls.__embedding_function_registry_alias__ = key
            return cls

        return decorator

    def reset(self) -> None:
        """Clear all registered functions."""
        self._functions = {}

    def get(self, name: str) -> type[EmbeddingFunction]:
        """Look up a registered `EmbeddingFunction` class by alias or class name."""
        return self._functions[name]

    def list_functions(self) -> list[str]:
        """Return a copy of registered function names in registration order."""
        return list(self._functions)

    def parse_functions(
        self, metadata: Mapping[bytes | str, bytes | str] | None
    ) -> dict[str, EmbeddingFunctionConfig]:
        """Restore embedding function configs keyed by vector column from Arrow schema metadata."""
        if metadata is None:
            return {}
        serialized = metadata.get(b"embedding_functions", metadata.get("embedding_functions"))
        if serialized is None:
            return {}
        text = serialized.decode("utf-8") if isinstance(serialized, bytes) else serialized
        raw_list = json.loads(text)
        result: dict[str, EmbeddingFunctionConfig] = {}
        for obj in raw_list:
            cls = self.get(obj["name"])
            resolved = cls._resolve_variables(obj["model"])
            func = cls(**resolved)
            func._original_args = obj["model"]
            result[obj["vector_column"]] = EmbeddingFunctionConfig(
                vector_column=obj["vector_column"],
                source_column=obj["source_column"],
                function=func,
            )
        return result

    def function_to_metadata(self, conf: EmbeddingFunctionConfig) -> dict[str, Any]:
        """Serialize one `EmbeddingFunctionConfig` to the LanceDB metadata dictionary format."""
        func = conf.function
        name = getattr(func, "__embedding_function_registry_alias__", func.__class__.__name__)
        return {
            "name": name,
            "model": func.safe_model_dump(),
            "source_column": conf.source_column,
            "vector_column": conf.vector_column,
        }

    def get_table_metadata(self, func_list: list[EmbeddingFunctionConfig] | None) -> dict[str, bytes] | None:
        """Serialize embedding configs into Arrow table metadata matching LanceDB."""
        if not func_list:
            return None
        json_data = [self.function_to_metadata(func) for func in func_list]
        metadata = json.dumps(json_data, indent=2).encode("utf-8")
        return {"embedding_functions": metadata}

    def set_var(self, name: str, value: str) -> None:
        """Bind a registry variable referenced in config values via `$var:name`."""
        if ":" in name:
            raise ValueError("Variable names cannot contain colons")
        self._variables[name] = value

    def get_var(self, name: str) -> str:
        """Return a bound registry variable."""
        return self._variables[name]


__REGISTRY__ = EmbeddingFunctionRegistry()


def register(name: str | None = None):
    return __REGISTRY__.get_instance().register(name)


def get_registry() -> EmbeddingFunctionRegistry:
    """Return the global `EmbeddingFunctionRegistry` singleton."""
    return __REGISTRY__.get_instance()
