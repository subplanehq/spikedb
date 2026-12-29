"""Turns what callers pass as rows into the Arrow types the library stores.

A list of numbers with a fixed length is a vector, at the top level of a row. Vectors are float32,
or uint8 for bytes that are compared bit by bit.
Other types are stored as they are. Anything that would lose information is refused, by column name.

`pyarrow.compute` is imported where rows come in, because it is a quarter of the package's import
time and searching does not need it.
"""

import json
from array import array
from collections import Counter
from collections.abc import Iterable, Mapping
from math import isfinite
from typing import Any

import pyarrow as pa

from .exceptions import DimensionError, InvalidInputError

EMBEDDING_FIELD_KEY = b"artery.embedding_function"
EMBEDDING_SCHEMA_KEY = b"embedding_functions"


def is_vector(kind: pa.DataType) -> bool:
    return pa.types.is_fixed_size_list(kind) and (pa.types.is_float32(kind.value_type) or pa.types.is_uint8(kind.value_type))


def is_unindexed(kind: pa.DataType) -> bool:
    """Whether filters have to read the column."""
    if is_list(kind) and not is_vector(kind):
        item = kind.value_type
        return pa.types.is_floating(item) or is_list(item) or (is_unindexed(item) and not pa.types.is_uint64(item))
    plain = (
        pa.types.is_uint64(kind)
        or pa.types.is_binary(kind)
        or pa.types.is_fixed_size_binary(kind)
        or pa.types.is_decimal(kind)
        or pa.types.is_null(kind)
        or pa.types.is_map(kind)
    )
    return plain or (pa.types.is_nested(kind) and not is_vector(kind))


def is_list(kind: pa.DataType) -> bool:
    return pa.types.is_list(kind) or pa.types.is_large_list(kind) or pa.types.is_fixed_size_list(kind)


def _is_number(kind: pa.DataType) -> bool:
    return pa.types.is_floating(kind) or pa.types.is_integer(kind)


def _suggests_vector(name: str) -> bool:
    """Whether LanceDB takes a list of numbers in a column of this name for a vector."""
    name = name.lower()
    return "vector" in name or "embedding" in name


def stored_type(kind: pa.DataType, name: str) -> pa.DataType:
    """The type a column or anything in it is stored as: the same but for the layouts of one type that
    Arrow has several of."""
    types = pa.types
    if isinstance(kind, pa.BaseExtensionType):
        storage = stored_type(kind.storage_type, name)
        return kind if storage == kind.storage_type and not is_vector(storage) else storage
    if types.is_dictionary(kind):
        return stored_type(kind.value_type, name)
    if types.is_string(kind) or types.is_large_string(kind) or types.is_string_view(kind):
        return pa.string()
    if types.is_binary(kind) or types.is_large_binary(kind) or types.is_binary_view(kind):
        return pa.binary()
    if types.is_struct(kind):
        return pa.struct([field.with_type(stored_type(field.type, f"{name}.{field.name}")) for field in kind])
    if types.is_map(kind):
        return pa.map_(
            kind.key_field.with_type(stored_type(kind.key_type, f"{name}.key")),
            kind.item_field.with_type(stored_type(kind.item_type, f"{name}.value")),
            keys_sorted=kind.keys_sorted,
        )
    if types.is_fixed_size_list(kind):
        return pa.list_(kind.value_field.with_type(stored_type(kind.value_type, name)), kind.list_size)
    if types.is_list(kind) or types.is_large_list(kind) or types.is_list_view(kind) or types.is_large_list_view(kind):
        return pa.list_(kind.value_field.with_type(stored_type(kind.value_type, name)))
    if types.is_decimal(kind):
        return kind if kind.bit_width >= 128 else pa.decimal128(kind.precision, kind.scale)
    if (
        types.is_null(kind) or types.is_boolean(kind) or types.is_integer(kind) or types.is_floating(kind)
        or types.is_date(kind) or types.is_time(kind) or types.is_timestamp(kind) or types.is_duration(kind)
        or types.is_fixed_size_binary(kind)
    ):
        return kind
    raise InvalidInputError(f"column '{name}' has type {kind}, which ArteryDB does not store")


def _stored_field(field: pa.Field) -> pa.Field:
    kind = stored_type(field.type, field.name)
    if pa.types.is_fixed_size_list(kind) and _is_number(kind.value_type) and not is_vector(kind):
        kind = pa.list_(pa.float32(), kind.list_size)
    return field.with_type(kind)


def as_schema(schema: Any) -> pa.Schema:
    """An Arrow schema, from itself or from a `LanceModel` class."""
    return schema.to_arrow_schema() if hasattr(schema, "to_arrow_schema") else schema


def _embedding_raw(schema: pa.Schema) -> bytes | None:
    meta = schema.metadata
    if not meta:
        return None
    raw = meta.get(EMBEDDING_SCHEMA_KEY, meta.get("embedding_functions"))
    if raw is None:
        return None
    return raw if isinstance(raw, bytes) else raw.encode("utf-8")


def embed_metadata(schema: pa.Schema) -> pa.Schema:
    """Copy table-level `b"embedding_functions"` configs onto each vector field under `b"artery.embedding_function"`."""
    raw = _embedding_raw(schema)
    if raw is None:
        return schema
    configs = json.loads(raw.decode("utf-8"))
    by_vec = {
        cfg["vector_column"]: json.dumps(cfg, separators=(",", ":")).encode("utf-8")
        for cfg in configs
    }
    fields = []
    for field in schema:
        encoded = by_vec.get(field.name)
        if encoded is not None:
            meta = dict(field.metadata or {})
            meta[EMBEDDING_FIELD_KEY] = encoded
            field = field.with_metadata(meta)
        fields.append(field)
    return pa.schema(fields, metadata=schema.metadata)


def restore_metadata(schema: pa.Schema) -> pa.Schema:
    """Reconstruct table-level `b"embedding_functions"` from field notes and strip internal keys."""
    configs = []
    fields = []
    found = False
    for field in schema:
        meta = field.metadata
        if meta and EMBEDDING_FIELD_KEY in meta:
            found = True
            cfg = json.loads(meta[EMBEDDING_FIELD_KEY].decode("utf-8"))
            configs.append(cfg)
            cleaned = {k: v for k, v in meta.items() if k != EMBEDDING_FIELD_KEY}
            field = field.with_metadata(cleaned or None)
        fields.append(field)
    if not found:
        return schema
    table_meta = dict(schema.metadata or {})
    table_meta[EMBEDDING_SCHEMA_KEY] = json.dumps(configs, indent=2).encode("utf-8")
    return pa.schema(fields, metadata=table_meta)


def embed_data(data: Any, schema: pa.Schema) -> Any:
    """Populate missing or all-null vector columns using registered embedding functions."""
    raw = _embedding_raw(schema)
    if raw is None:
        return data
    from .embeddings import EmbeddingFunctionRegistry

    configs = EmbeddingFunctionRegistry.get_instance().parse_functions(
        {EMBEDDING_SCHEMA_KEY: raw}
    )
    if not configs:
        return data
    table = _read(data, schema)
    if table.num_rows == 0:
        return table
    changed = False
    for vec_col, conf in configs.items():
        src_col = conf.source_column
        if src_col not in table.column_names:
            continue
        has_vec = vec_col in table.column_names
        if has_vec and table.column(vec_col).null_count < table.num_rows:
            continue
        values = table.column(src_col).to_pylist()
        sources = [(index, value) for index, value in enumerate(values) if value is not None]
        vectors = (
            conf.function.compute_source_embeddings([value for _, value in sources])
            if sources
            else []
        )
        if len(vectors) != len(sources):
            raise InvalidInputError(
                f"embedding function for '{vec_col}' returned {len(vectors)} vectors for {len(sources)} inputs"
            )
        dim = (
            schema.field(vec_col).type.list_size
            if vec_col in schema.names and pa.types.is_fixed_size_list(schema.field(vec_col).type)
            else conf.function.ndims()
        )
        rows = [None] * len(values)
        for (index, _), vector in zip(sources, vectors):
            rows[index] = None if vector is None else (vector.tolist() if hasattr(vector, "tolist") else list(vector))
        arr = pa.array(rows, type=pa.list_(pa.float32(), dim))
        if has_vec:
            table = table.set_column(table.column_names.index(vec_col), vec_col, arr)
        else:
            table = table.append_column(vec_col, arr)
        changed = True
    if changed:
        meta = dict(schema.metadata or {})
        meta.update(table.schema.metadata or {})
        if _embedding_raw(table.schema) is None:
            meta[EMBEDDING_SCHEMA_KEY] = raw
        table = table.replace_schema_metadata(meta or None)
    return table


def stored_schema(schema: pa.Schema) -> pa.Schema:
    """`schema` in stored types, keeping nullability, per-field metadata and table metadata."""
    persisted = embed_metadata(schema)
    return pa.schema([_stored_field(field) for field in persisted], metadata=persisted.metadata)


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
        if not (is_list(field.type) and _is_number(field.type.value_type)):
            continue
        at = -1 if schema is None else schema.get_field_index(field.name)
        target = field if at < 0 else _stored_field(schema.field(at))
        if not (is_vector(target.type) or pa.types.is_fixed_size_list(field.type) or (at < 0 and _suggests_vector(field.name))):
            continue
        rows = table.column(i).to_pylist()
        if is_vector(target.type):
            dim = target.type.list_size
        elif pa.types.is_fixed_size_list(field.type):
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
        kind = target.type if is_vector(target.type) else pa.list_(pa.float32(), dim)
        if at < 0 and pa.types.is_integer(field.type.value_type) and float(fill_value).is_integer() and _suggests_vector(field.name):
            kind = pa.list_(pa.int64())
        try:
            table = table.set_column(i, field.name, pa.array(rows, kind))
        except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError) as error:
            raise InvalidInputError(f"column '{field.name}' does not fit {kind}: {error}") from error
    return table if all(keep) else table.filter(pa.array(keep))


def _read(data: Any, schema: pa.Schema | None) -> pa.Table:
    if isinstance(data, pa.Table):
        return data
    if isinstance(data, pa.RecordBatch):
        return pa.Table.from_batches([data])
    if isinstance(data, pa.RecordBatchReader):
        return data.read_all()
    if hasattr(data, "to_arrow"):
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
        if is_list(field.type) and _is_number(field.type.value_type) and not pa.types.is_fixed_size_list(field.type) and _suggests_vector(field.name):
            lengths = pc.unique(pc.drop_null(pc.list_value_length(column))).to_pylist()
            if len(lengths) != 1:
                raise DimensionError(
                    f"Vector column '{field.name}' has variable length vectors: "
                    f"found lengths {sorted(lengths)}"
                )
            field = field.with_type(pa.list_(pa.uint8() if _are_bytes(column) else pa.float32(), lengths[0]))
        field = _stored_field(field)
        fields.append(field)
        columns.append(_convert(column, field))
    inferred = pa.schema(fields, metadata=table.schema.metadata)
    return pa.table(columns, schema=embed_metadata(inferred))


def _are_bytes(column: pa.ChunkedArray) -> bool:
    """Whether every element is a whole number from 0 to 255, which LanceDB takes for a vector of bytes."""
    import pyarrow.compute as pc

    if not pa.types.is_integer(column.type.value_type):
        return False
    ends = pc.min_max(pc.list_flatten(column))
    return ends["min"].is_valid and ends["min"].as_py() >= 0 and ends["max"].as_py() <= 255


def _convert(column: pa.ChunkedArray, field: pa.Field) -> pa.ChunkedArray:
    if column.type == field.type and field.nullable and not is_vector(field.type):
        return column
    if is_vector(field.type) and is_list(column.type):
        _check_vectors(column, field)
    _check_names(column.type, field.type, field.name)
    try:
        column = column.cast(field.type)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as error:
        raise InvalidInputError(f"column '{field.name}' does not fit {field.type}: {error}") from error
    if not field.nullable and column.null_count:
        raise InvalidInputError(f"column '{field.name}' is not nullable but has nulls")
    return column


def _check_names(given: pa.DataType, wanted: pa.DataType, name: str) -> None:
    """Refuses fields that a struct does not have. Arrow would leave them out."""
    if pa.types.is_struct(given) and pa.types.is_struct(wanted):
        for field in given:
            if wanted.get_field_index(field.name) < 0:
                raise InvalidInputError(f"field '{name}.{field.name}' does not exist in table schema")
            _check_names(field.type, wanted.field(field.name).type, f"{name}.{field.name}")
    elif is_list(given) and is_list(wanted):
        _check_names(given.value_type, wanted.value_type, name)
    elif pa.types.is_map(given) and pa.types.is_map(wanted):
        _check_names(given.key_type, wanted.key_type, f"{name}.key")
        _check_names(given.item_type, wanted.item_type, f"{name}.value")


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


def altered(schema: pa.Schema, path: str, field: pa.Field) -> pa.Field:
    """`field` as the library takes it for the new type of column `path`."""
    half = pa.types.is_fixed_size_list(field.type) and pa.types.is_float16(field.type.value_type)
    stored = _stored_field(field)
    if is_vector(stored.type):
        meta = dict(schema.field(path).metadata or {}) if path in schema.names else {}
        meta.update(field.metadata or {})
        if half:
            meta[b"artery.encoding"] = b"f16"
        elif pa.types.is_fixed_size_list(stored.type) and pa.types.is_float32(stored.type.value_type):
            meta[b"artery.encoding"] = b"f32"
        return stored.with_metadata(meta or None)
    return stored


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
    if hasattr(value, "tolist"):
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
    if hasattr(value, "astype"):
        if value.ndim != 1:
            raise InvalidInputError(f"a query vector has one dimension, not {value.ndim}")
        vector = array("f")
        vector.frombytes(value.astype("float32").tobytes())
        return vector
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError(f"Unsupported query type: {type(value)}")
    try:
        return array("f", value)
    except TypeError as error:
        raise TypeError(f"Unsupported query type: {type(value)}") from error
