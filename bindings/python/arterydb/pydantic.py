"""Table schemas as pydantic models, as in `lancedb.pydantic`:

    class Document(LanceModel):
        id: int
        text: str
        vector: Vector(768)

    table = db.create_table("documents", schema=Document)
    table.add([Document(id=1, text="hello", vector=[...])])
    table.search(query).to_pydantic(Document)
"""

import types
import typing
from typing import Annotated, Any

import pyarrow as pa
import pydantic

from .exceptions import InvalidInputError

_SCALARS = {bool: pa.bool_(), int: pa.int64(), float: pa.float64(), str: pa.string()}


class _Dimensions(int):
    """Marks a list annotation as a vector of this many numbers."""


def Vector(dim: int, value_type: pa.DataType = pa.float32(), nullable: bool = True) -> Any:
    """The type of a vector field with `dim` numbers. Vectors are always stored as float32 or smaller."""
    if not pa.types.is_floating(value_type):
        raise InvalidInputError(f"a vector holds floats, not {value_type}")
    to_list = pydantic.BeforeValidator(lambda value: value.tolist() if hasattr(value, "tolist") else value)
    kind = Annotated[list[float], pydantic.Field(min_length=dim, max_length=dim), to_list, _Dimensions(dim)]
    return Annotated[kind | None, _Dimensions(dim)] if nullable else kind


def _dimensions(annotation: Any, metadata: Any = ()) -> int | None:
    for mark in (*metadata, *getattr(annotation, "__metadata__", ())):
        if isinstance(mark, _Dimensions):
            return int(mark)
    return None


def _field(name: str, info: "pydantic.fields.FieldInfo") -> pa.Field:
    kind, nullable = info.annotation, False
    dim = _dimensions(kind, info.metadata)
    if typing.get_origin(kind) in (typing.Union, types.UnionType):
        options = [option for option in typing.get_args(kind) if option is not type(None)]
        nullable = len(options) < len(typing.get_args(kind))
        if len(options) != 1:
            raise InvalidInputError(f"field '{name}' has more than one type")
        kind = options[0]
        dim = dim or _dimensions(kind)
    if dim is not None:
        return pa.field(name, pa.list_(pa.float32(), dim), nullable)
    if kind not in _SCALARS:
        raise InvalidInputError(
            f"field '{name}' has type {kind}, which ArteryDB does not store; use bool, int, float, str or Vector(dim)"
        )
    return pa.field(name, _SCALARS[kind], nullable)


class LanceModel(pydantic.BaseModel):
    """A row. The class is a table's schema."""

    @classmethod
    def to_arrow_schema(cls) -> pa.Schema:
        return pa.schema([_field(name, info) for name, info in cls.model_fields.items()])

    @classmethod
    def field_names(cls) -> list[str]:
        return list(cls.model_fields)
