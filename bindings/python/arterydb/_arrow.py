"""Turns what callers pass as rows into the Arrow types the library stores.

The library stores bool, int64, float64, utf8 and fixed-size float32 vectors. Narrower numbers are
widened. Anything that would lose information is refused, by column name.

`pyarrow.compute` is imported where rows come in, because it is a quarter of the package's import
time and searching does not need it.
"""

from array import array
from collections import Counter
from collections.abc import Iterable, Mapping
from math import isfinite
from typing import Any

import pyarrow as pa

from .exceptions import DimensionError, InvalidInputError


def is_vector(kind: pa.DataType) -> bool:
    return pa.types.is_fixed_size_list(kind)


def _is_list(kind: pa.DataType) -> bool:
    return pa.types.is_list(kind) or pa.types.is_large_list(kind) or pa.types.is_fixed_size_list(kind)


def _is_number(kind: pa.DataType) -> bool:
    return pa.types.is_floating(kind) or pa.types.is_integer(kind)


def stored_type(field: pa.Field) -> pa.DataType | None:
    """The type a column is stored as. `None` if it is a list of numbers of unknown length."""
    kind = field.type
    if pa.types.is_dictionary(kind):
        kind = kind.value_type
    if pa.types.is_boolean(kind):
        return pa.bool_()
    if pa.types.is_integer(kind):
        return pa.int64()
    if pa.types.is_floating(kind):
        return pa.float64()
    if pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_string_view(kind):
        return pa.string()
    if _is_list(kind) and _is_number(kind.value_type):
        return pa.list_(pa.float32(), kind.list_size) if is_vector(kind) else None
    raise InvalidInputError(
        f"column '{field.name}' has type {field.type}, which ArteryDB does not store; "
        "it stores booleans, integers, floats, strings and vectors"
    )


def as_schema(schema: Any) -> pa.Schema:
    """An Arrow schema, from itself or from a `LanceModel` class."""
    return schema.to_arrow_schema() if hasattr(schema, "to_arrow_schema") else schema


def stored_schema(schema: pa.Schema) -> pa.Schema:
    """`schema` in stored types, keeping nullability and per-field metadata."""
    fields = []
    for field in schema:
        kind = stored_type(field)
        if kind is None:
            raise InvalidInputError(
                f"column '{field.name}' needs a fixed vector length; declare it as "
                "pa.list_(pa.float32(), dim)"
            )
        fields.append(field.with_type(kind))
    return pa.schema(fields)


def to_table(
    data: Any, schema: pa.Schema | None = None, on_bad_vectors: str = "error", fill_value: float = 0.0,
    partial: bool = False,
) -> pa.Table:
    """Rows in any form LanceDB accepts, as one Arrow table in stored types.

    With `schema`, the result has exactly its columns; missing nullable ones become null, or stay
    missing if `partial`.
    `on_bad_vectors` says what to do with a vector that is missing, has the wrong length, or holds a
    number that is not finite: `error`, `drop` the row, `fill` the gaps with `fill_value`, or store `null`.
    """
    if on_bad_vectors not in ("error", "drop", "fill", "null"):
        raise ValueError(f"on_bad_vectors must be 'error', 'drop', 'fill' or 'null', not {on_bad_vectors!r}")
    table = _read(data, schema)
    if len(set(table.column_names)) != table.num_columns:
        raise InvalidInputError(f"two columns have the same name: {', '.join(table.column_names)}")
    if on_bad_vectors != "error":
        table = _repair(table, schema, on_bad_vectors, fill_value)
    if schema is None:
        return _infer(table)
    target = stored_schema(schema)
    for name in table.column_names:
        if target.get_field_index(name) < 0:
            raise InvalidInputError(f"field '{name}' does not exist in table schema")
    if partial:
        target = pa.schema([field for field in target if field.name in table.column_names])
    columns = []
    for field in target:
        if table.schema.get_field_index(field.name) < 0:
            if not field.nullable:
                raise InvalidInputError(f"column '{field.name}' is missing and not nullable")
            columns.append(pa.nulls(table.num_rows, field.type))
        else:
            columns.append(_convert(table.column(field.name), field))
    return pa.table(columns, schema=target)


def _repair(table: pa.Table, schema: pa.Schema | None, how: str, fill_value: float) -> pa.Table:
    """Replaces or drops bad vectors. Without a schema, the most common length is the right one."""
    keep = [True] * table.num_rows
    for i, field in enumerate(table.schema):
        if not (_is_list(field.type) and _is_number(field.type.value_type)):
            continue
        rows = table.column(i).to_pylist()
        at = -1 if schema is None else schema.get_field_index(field.name)
        if at >= 0 and is_vector(schema.field(at).type):
            dim = schema.field(at).type.list_size
        elif is_vector(field.type):
            dim = field.type.list_size
        else:
            lengths = Counter(len(row) for row in rows if row is not None)
            if not lengths:
                continue
            dim = lengths.most_common(1)[0][0]
        for j, row in enumerate(rows):
            if row is not None and len(row) == dim and all(x is not None and isfinite(x) for x in row):
                continue
            if how == "fill":
                row = [x if x is not None and isfinite(x) else fill_value for x in (row or [])[:dim]]
                rows[j] = row + [fill_value] * (dim - len(row))
            else:
                rows[j] = None
                keep[j] = keep[j] and how != "drop"
        table = table.set_column(i, field.name, pa.array(rows, pa.list_(pa.float32(), dim)))
    return table if all(keep) else table.filter(pa.array(keep))


def _read(data: Any, schema: pa.Schema | None) -> pa.Table:
    if isinstance(data, pa.Table):
        return data
    if isinstance(data, pa.RecordBatch):
        return pa.Table.from_batches([data])
    if isinstance(data, pa.RecordBatchReader):
        return data.read_all()
    if hasattr(data, "to_arrow"):  # polars, and result builders
        table = data.to_arrow()
        return table.read_all() if isinstance(table, pa.RecordBatchReader) else table
    if type(data).__module__.partition(".")[0] == "pandas":
        return pa.Table.from_pandas(data, preserve_index=False)
    if isinstance(data, Mapping):
        raise InvalidInputError("rows must be a list of dictionaries, not one dictionary")
    if not isinstance(data, Iterable) or isinstance(data, (str, bytes)):
        raise TypeError(f"cannot read rows from {type(data).__name__}")
    items = list(data)
    if not items:
        if schema is None:
            raise InvalidInputError("Cannot create table from empty list without a schema")
        return stored_schema(schema).empty_table()
    if isinstance(items[0], (pa.RecordBatch, pa.Table)):
        return pa.concat_tables([_read(item, schema) for item in items])
    return _from_dicts(items)


def _from_dicts(items: list) -> pa.Table:
    items = [item.model_dump() if hasattr(item, "model_dump") else item for item in items]
    names: dict[str, None] = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise TypeError(f"rows must be dictionaries, not {type(item).__name__}")
        names.update(dict.fromkeys(item))
    columns = {}
    for name in names:
        values = [item.get(name) for item in items]
        try:
            columns[name] = pa.array(values)
        except (pa.ArrowInvalid, pa.ArrowTypeError) as error:
            raise InvalidInputError(f"column '{name}': {error}") from error
    return pa.table(columns)


def _infer(table: pa.Table) -> pa.Table:
    import pyarrow.compute as pc

    fields, columns = [], []
    for field, column in zip(table.schema, table.columns):
        if pa.types.is_null(field.type):
            raise InvalidInputError(f"column '{field.name}' has only nulls; pass a schema to give it a type")
        kind = stored_type(field)
        if kind is None:
            lengths = pc.unique(pc.drop_null(pc.list_value_length(column))).to_pylist()
            if len(lengths) != 1:
                raise DimensionError(
                    f"Vector column '{field.name}' has variable length vectors: "
                    f"found lengths {sorted(lengths)}"
                )
            kind = pa.list_(pa.float32(), lengths[0])
        field = field.with_type(kind)
        fields.append(field)
        columns.append(_convert(column, field))
    return pa.table(columns, schema=pa.schema(fields))


def _convert(column: pa.ChunkedArray, field: pa.Field) -> pa.ChunkedArray:
    if column.type == field.type and field.nullable and not is_vector(field.type):
        return column
    if is_vector(field.type) and _is_list(column.type):
        _check_vectors(column, field)
    try:
        column = column.cast(field.type)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as error:
        raise InvalidInputError(f"column '{field.name}' does not fit {field.type}: {error}") from error
    if not field.nullable and column.null_count:
        raise InvalidInputError(f"column '{field.name}' is not nullable but has nulls")
    return column


def _check_vectors(column: pa.ChunkedArray, field: pa.Field) -> None:
    import pyarrow.compute as pc

    lengths = pc.list_value_length(column)
    longest = pc.min_max(lengths)
    for length in (longest["min"].as_py(), longest["max"].as_py()):
        if length is not None and length != field.type.list_size:
            raise DimensionError(
                f"Vector column '{field.name}' has {field.type.list_size} dimensions, "
                f"but a row has {length}"
            )
    if pc.list_flatten(column).null_count:
        raise InvalidInputError(f"Vector column '{field.name}' has null values")


def assignment(values: Mapping[str, Any], schema: pa.Schema) -> pa.Table:
    """One row holding `values`, each converted to the type of its column as SQL would."""
    fields, columns = [], []
    for name, value in values.items():
        if schema.get_field_index(name) < 0:
            raise InvalidInputError(f"field '{name}' does not exist in table schema")
        field = schema.field(name)
        fields.append(field)
        columns.append(_convert(pa.chunked_array([_one(value, field)]), field))
    return pa.table(columns, schema=pa.schema(fields))


def _one(value: Any, field: pa.Field) -> pa.Array:
    if hasattr(value, "tolist"):  # NumPy
        value = value.tolist()
    if value is None or is_vector(field.type):
        value = None if value is None else list(value)
        return pa.array([value], pa.list_(pa.float32()) if value is not None else field.type)
    try:
        if isinstance(value, float) and pa.types.is_integer(field.type):
            value = int(value)
        return pa.array([value]).cast(field.type, safe=False)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError, OverflowError, ValueError) as error:
        raise InvalidInputError(f"{value!r} does not fit column '{field.name}' of type {field.type}: {error}") from error


def several_vectors(value: Any) -> bool:
    """Whether `value` is a list of vectors and not one vector."""
    if hasattr(value, "ndim"):
        return value.ndim == 2 and len(value) > 0
    if not isinstance(value, (list, tuple)) or not value:
        return False
    return isinstance(value[0], (list, tuple, pa.Array)) or getattr(value[0], "ndim", 0) > 0


def query_vector(value: Any) -> array:
    """One query vector as 32-bit floats, from a list, tuple, NumPy or Arrow array.

    The library refuses NaN and infinities, here and in rows, so nothing is checked twice.
    """
    if isinstance(value, (pa.Array, pa.ChunkedArray)):
        value = value.to_pylist()
    if hasattr(value, "astype"):  # NumPy: copy the memory, not the numbers one by one
        if value.ndim != 1:
            raise InvalidInputError(f"a query vector has one dimension, not {value.ndim}")
        vector = array("f")
        vector.frombytes(value.astype("float32").tobytes())
        return vector
    if isinstance(value, (bytes, bytearray, memoryview)):  # array() would take these as raw floats
        raise TypeError(f"Unsupported query type: {type(value)}")
    try:
        return array("f", value)
    except TypeError as error:
        raise TypeError(f"Unsupported query type: {type(value)}") from error
