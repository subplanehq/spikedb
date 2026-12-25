"""Table schemas as pydantic models, as in `lancedb.pydantic`:

    class Document(LanceModel):
        id: int
        text: str
        vector: Vector(768)

    table = db.create_table("documents", schema=Document)
    table.add([Document(id=1, text="hello", vector=[...])])
    table.search(query).to_pydantic(Document)
"""

import enum
import types
import typing
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any

import pyarrow as pa
import pydantic

from .exceptions import InvalidInputError

_SCALARS = {
    bool: pa.bool_(),
    int: pa.int64(),
    float: pa.float64(),
    str: pa.string(),
    bytes: pa.binary(),
    date: pa.date32(),
    datetime: pa.timestamp("us"),
    time: pa.time64("us"),
    timedelta: pa.duration("us"),
}


class _VectorType:
    """Marks a list annotation as a vector."""

    def __init__(self, kind: pa.DataType) -> None:
        self.kind = kind


def Vector(dim: int, value_type: pa.DataType = pa.float32(), nullable: bool = True) -> Any:
    """The type of a vector field with `dim` numbers. They are stored as float32 or smaller, or
    as uint8 for vectors of bytes, which are compared by hamming distance."""
    if not (pa.types.is_floating(value_type) or pa.types.is_uint8(value_type)):
        raise InvalidInputError(f"a vector holds floats or uint8, not {value_type}")
    is_bytes = pa.types.is_uint8(value_type)
    mark = _VectorType(pa.list_(pa.uint8() if is_bytes else pa.float32(), dim))
    to_list = pydantic.BeforeValidator(lambda value: value.tolist() if hasattr(value, "tolist") else value)
    kind = Annotated[list[int if is_bytes else float], pydantic.Field(min_length=dim, max_length=dim), to_list, mark]
    return Annotated[kind | None, mark] if nullable else kind


def _vector_type(annotation: Any, metadata: Any = ()) -> pa.DataType | None:
    for mark in (*metadata, *getattr(annotation, "__metadata__", ())):
        if isinstance(mark, _VectorType):
            return mark.kind
    return None


def _optional(name: str, kind: Any) -> tuple[Any, bool]:
    """The type without `None`, and whether that was an option."""
    if typing.get_origin(kind) not in (typing.Union, types.UnionType):
        return kind, False
    options = [option for option in typing.get_args(kind) if option is not type(None)]
    if len(options) != 1:
        raise InvalidInputError(f"field '{name}' has more than one type")
    return options[0], len(options) < len(typing.get_args(kind))


def _arrow_type(name: str, kind: Any) -> pa.DataType:
    if (vector := _vector_type(kind)) is not None:
        return vector
    if typing.get_origin(kind) is Annotated:
        return _arrow_type(name, typing.get_args(kind)[0])
    if kind in _SCALARS:
        return _SCALARS[kind]
    if typing.get_origin(kind) is typing.Literal:
        return _one_type(name, typing.get_args(kind))
    if typing.get_origin(kind) in (list, tuple):
        items = {item for item in typing.get_args(kind) if item is not Ellipsis}
        if len(items) == 1:
            item, _ = _optional(name, items.pop())
            # LanceDB says that items may be null either way.
            return pa.list_(pa.field("item", _arrow_type(name, item), True))
    if isinstance(kind, type) and issubclass(kind, enum.Enum):
        return _one_type(name, [member.value for member in kind])
    if isinstance(kind, type) and issubclass(kind, pydantic.BaseModel):
        return pa.struct([_field(inner, info) for inner, info in kind.model_fields.items()])
    raise InvalidInputError(f"field '{name}' has type {kind}, which ArteryDB does not store")


def _one_type(name: str, values: Any) -> pa.DataType:
    kinds = {type(value) for value in values}
    if len(kinds) != 1:
        raise InvalidInputError(f"field '{name}' has values of several types")
    return _arrow_type(name, kinds.pop())


def _get_extra(info: "pydantic.fields.FieldInfo", key: str) -> Any:
    extra = info.json_schema_extra
    return extra.get(key) if isinstance(extra, dict) else None


def _field(name: str, info: "pydantic.fields.FieldInfo") -> pa.Field:
    vec_func = _get_extra(info, "vector_column_for")
    if vec_func is not None:
        return pa.field(name, pa.list_(pa.float32(), vec_func.ndims()), True)
    kind, nullable = _optional(name, info.annotation)
    vector = _vector_type(info.annotation, info.metadata)
    return pa.field(name, _arrow_type(name, kind) if vector is None else vector, nullable)


class LanceModel(pydantic.BaseModel):
    """A row. The class is a table's schema."""

    @classmethod
    def to_arrow_schema(cls) -> pa.Schema:
        schema = pa.schema([_field(name, info) for name, info in cls.model_fields.items()])
        functions = cls.parse_embedding_functions()
        if functions:
            from .embeddings import EmbeddingFunctionRegistry

            metadata = EmbeddingFunctionRegistry.get_instance().get_table_metadata(functions)
            if metadata:
                schema = schema.with_metadata(metadata)
        return schema

    @classmethod
    def parse_embedding_functions(cls) -> list[Any]:
        vec_and_func = []
        for name, field_info in cls.model_fields.items():
            if field_info.exclude is True:
                continue
            func = _get_extra(field_info, "vector_column_for")
            if func is not None:
                vec_and_func.append((name, func))
        if not vec_and_func:
            return []
        from .embeddings import EmbeddingFunctionConfig

        configs = []
        for vec_col, func in vec_and_func:
            for src_col, field_info in cls.model_fields.items():
                if field_info.exclude is True:
                    continue
                if _get_extra(field_info, "source_column_for") is func:
                    configs.append(
                        EmbeddingFunctionConfig(
                            source_column=src_col,
                            vector_column=vec_col,
                            function=func,
                        )
                    )
        return configs

    @classmethod
    def field_names(cls) -> list[str]:
        return list(cls.model_fields)
