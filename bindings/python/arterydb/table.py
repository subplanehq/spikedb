"""Tables: rows in, searches out."""

import json
from array import array
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pyarrow as pa

from . import _arrow, _handles, _native, _threads
from .exceptions import InvalidInputError, NotFoundError
from .index import FTS, IndexConfig, IndexStatistics, text_rules
from .merge import MergeInsertBuilder, MergeResult
from .query import METRICS, QueryBuilder
from .versions import (
    AddColumnsResult,
    AddResult,
    AlterColumnsResult,
    Branches,
    CleanupStats,
    DeleteResult,
    DropColumnsResult,
    Tags,
    UpdateResult,
)

if TYPE_CHECKING:
    from .db import DBConnection


class Table:
    """Made by `DBConnection.create_table` and `open_table`. Several threads can use one at the same time."""

    def __init__(self, db: "DBConnection", shared: _handles.SharedTable):
        self._db = db
        self._latest = shared
        self._old: _handles.SharedTable | None = None

    @property
    def _shared(self) -> _handles.SharedTable:
        return self._old or self._latest

    def _release_old(self) -> None:
        if self._old is not None:
            self._old.close()

    @property
    def name(self) -> str:
        return self._latest.name

    @property
    def _raw_schema(self) -> pa.Schema:
        with self._shared.use() as table:
            result = _native.call_out("artery_table_schema", table)
        return _native.take_table(result).schema

    @property
    def schema(self) -> pa.Schema:
        return _arrow.restore_metadata(self._raw_schema)

    @property
    def embedding_functions(self) -> dict[str, Any]:
        """Mapping from vector column name to its configured `EmbeddingFunctionConfig`."""
        meta = self.schema.metadata
        if not meta or (_arrow.EMBEDDING_SCHEMA_KEY not in meta and "embedding_functions" not in meta):
            return {}
        from .embeddings import EmbeddingFunctionRegistry

        return EmbeddingFunctionRegistry.get_instance().parse_functions(meta)

    def count_rows(self, filter: str | None = None) -> int:
        with self._shared.use() as table:
            return _native.call_out("artery_table_count", table, *_native.text(filter or ""))

    def add(self, data: Any, mode: str = "append", on_bad_vectors: str = "error", fill_value: float = 0.0) -> AddResult:
        """Appends rows, or replaces every row with `mode="overwrite"`.

        `on_bad_vectors` and `fill_value` are as in `DBConnection.create_table`.
        """
        if mode not in ("append", "overwrite"):
            raise ValueError(f"mode must be 'append' or 'overwrite', not {mode!r}")
        schema = self.schema
        data = _arrow.embed_data(data, schema)
        rows = _arrow.to_table(data, schema, on_bad_vectors, fill_value)
        if mode == "overwrite":
            if self._old:
                raise InvalidInputError("table cannot be modified when a specific version is checked out")
            if self.current_branch() is not None:
                raise InvalidInputError("overwrite is not supported on a branch")
            self._release_old()
            return AddResult(self._db.create_table(self.name, rows, mode="overwrite").version)
        buffer, arguments = _native.rows(rows)
        with self._shared.use() as table:
            _native.call("artery_table_add", table, *arguments)
        del buffer
        return AddResult(_native.last_version())

    def delete(self, where: str) -> DeleteResult:
        """Deletes the rows matching a SQL condition."""
        with self._shared.use() as table:
            deleted = _native.call_out("artery_table_delete", table, *_native.text(where))
        return DeleteResult(deleted, _native.last_version())

    def update(
        self, where: str | None = None, values: dict[str, Any] | None = None, *, values_sql: dict[str, str] | None = None
    ) -> UpdateResult:
        """Sets columns of the rows matching `where`, or of every row, in one step.

        `values` are plain values, converted to the type of their column. `values_sql` are SQL expressions
        instead, which see each row as it was: `values_sql={"price": "price * 0.9"}`. The rows move to the end of the
        table, and searches scan them until the next `optimize`.
        """
        if values is not None and values_sql is not None:
            raise ValueError("give values or values_sql, not both")
        if values is None and values_sql is None:
            raise ValueError("update needs values or values_sql")
        if not values and not values_sql:
            raise InvalidInputError("update needs at least one column to set")
        options = json.dumps({"where": where or "", "set": values_sql or {}}).encode()
        buffer, arguments = _native.rows(_arrow.assignment(values, self.schema)) if values else (None, (None, 0))
        with self._shared.use() as table:
            result = _native.call_out("artery_table_update", table, options, len(options), *arguments)
        del buffer
        version = _native.last_version()
        return UpdateResult(_native.take_json(result)["updated"], version)

    def merge_insert(self, on: str | list[str]) -> MergeInsertBuilder:
        """Updates, adds and deletes rows by comparing new ones to the table on the columns `on`.

        To replace rows that exist and add the others:
        `table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(rows)`.
        """
        return MergeInsertBuilder(self, on)

    def _merge(self, options: bytes, data: Any, on_bad_vectors: str, fill_value: float) -> MergeResult:
        schema = self.schema
        data = _arrow.embed_data(data, schema)
        rows = _arrow.to_table(data, schema, on_bad_vectors, fill_value, partial=True)
        buffer, arguments = _native.rows(rows)
        with self._shared.use() as table:
            result = _native.call_out("artery_table_merge", table, options, len(options), *arguments)
        del buffer
        version = _native.last_version()
        done = _native.take_json(result)
        return MergeResult(done["updated"], done["inserted"], done["deleted"], version)

    def add_columns(self, transforms: dict[str, str] | pa.Field | list[pa.Field] | pa.Schema) -> AddColumnsResult:
        """Adds columns, without writing the stored rows again.

        `{"total": "price * amount"}` works a column out from the ones there are. Fields or a schema add
        columns that are null in every row.
        """
        if isinstance(transforms, dict):
            for name, expression in transforms.items():
                if not isinstance(expression, str):
                    raise TypeError(f"the expression for '{name}' is not a string")
            return AddColumnsResult(self._change_columns({"add": transforms}))
        fields = [transforms] if isinstance(transforms, pa.Field) else list(transforms)
        if not fields:
            return AddColumnsResult(self.version)
        return AddColumnsResult(self._change_columns({}, _arrow.stored_schema(pa.schema(fields))))

    def alter_columns(self, *alterations: dict[str, Any]) -> AlterColumnsResult:
        """Changes columns, each given as `{"path": "price", ...}` with one or more of these.

        `rename`: the new name. `nullable`: whether it may hold nulls. `data_type`: another Arrow type of
        the same kind, such as `pa.int32()` for an `int64` or `pa.date32()` for a timestamp. A vector
        cast to `float16` is stored in half the space and still reads as `float32`.
        """
        changes, types, now = [], [], self._raw_schema
        for i, given in enumerate(alterations):
            unknown = set(given) - {"path", "rename", "nullable", "data_type"}
            if unknown or "path" not in given:
                raise ValueError(f"an alteration has a path and rename, nullable or data_type, not {sorted(unknown)}")
            change = {key: value for key, value in given.items() if key != "data_type"}
            if (kind := given.get("data_type")) is not None:
                field = _arrow.altered(now, given["path"], pa.field(str(i), kind))
                change["type"] = field.name
                types.append(field)
            changes.append(change)
        return AlterColumnsResult(self._change_columns({"alter": changes}, pa.schema(types)))

    def drop_columns(self, columns: list[str]) -> DropColumnsResult:
        """Drops columns. `struct.field` drops a part of a struct.

        Their space is freed by the `optimize` that finds a fifth of a file to be dropped columns.
        """
        if isinstance(columns, str):
            raise TypeError("drop_columns takes a list of names")
        return DropColumnsResult(self._change_columns({"drop": list(columns)}))

    def _change_columns(self, options: dict[str, Any], schema: pa.Schema | None = None) -> int:
        raw = json.dumps(options).encode() if options else b""
        buffer, arguments = _native.rows(schema.empty_table()) if schema else (None, (None, 0))
        with self._shared.use() as table:
            _native.call("artery_table_change_columns", table, raw, len(raw), *arguments)
        del buffer
        return _native.last_version()

    @property
    def version(self) -> int:
        """The version the table shows. It starts at 1, and every write that changes something makes the next."""
        with self._shared.use() as table:
            return _native.call_out("artery_table_version", table)

    @property
    def tags(self) -> Tags:
        """Names for versions: `table.tags.create("before-import", table.version)`."""
        return Tags(self)

    def current_branch(self) -> str | None:
        """The branch this handle is scoped to, or `None` for `main`."""
        with self._shared.use() as table:
            return _native.take_json(_native.call_out("artery_table_current_branch", table))

    @property
    def branches(self) -> Branches:
        """Branches of the table: `table.branches.create("dev")`."""
        return Branches(self)

    def _branch_list(self) -> dict[str, Any]:
        with self._latest.use() as table:
            return _native.take_json(_native.call_out("artery_table_branches", table))

    def _branch_create(
        self, name: str, from_ref: str | None, from_version: int | None, from_tag: str | None
    ) -> "Table":
        options: dict[str, Any] = {"name": name}
        if from_ref is not None:
            options["from_ref"] = from_ref
        if from_version is not None:
            options["from_version"] = from_version
        if from_tag is not None:
            options["from_tag"] = from_tag
        raw = json.dumps(options).encode()
        with self._latest.use() as table:
            opened = _native.call_out("artery_table_create_branch", table, raw, len(raw))
        handle = _handles.from_branch_handle(self._latest.db, self.name, name, opened)
        return Table(self._db, _handles.SharedTable(self._latest.db, self.name, handle, branch=name))

    def _branch_checkout(self, name: str, version: int | None = None) -> "Table":
        db = self._latest.db
        if name == "main":
            shared = _handles.SharedTable(db, self.name, _handles.open_table(db, self.name))
            table = Table(self._db, shared)
        else:
            handle = _handles.open_branch(db, self.name, name)
            shared = _handles.SharedTable(db, self.name, handle, branch=name)
            table = Table(self._db, shared)
        if version is not None:
            table._old = shared.at(version)
        return table

    def _branch_delete(self, name: str) -> None:
        raw, length = _native.text(name)
        with self._latest.use() as table:
            _native.call("artery_table_delete_branch", table, raw, length)

    def _branch_diff(self, from_branch: str) -> dict[str, Any]:
        raw = json.dumps({"branch": from_branch}).encode()
        with self._latest.use() as table:
            return _native.take_json(_native.call_out("artery_table_branch_diff", table, raw, len(raw)))

    def _branch_cherry_pick(self, from_branch: str, dry_run: bool) -> dict[str, Any]:
        raw = json.dumps({"branch": from_branch, "dry_run": dry_run}).encode()
        with self._latest.use() as table:
            return _native.take_json(_native.call_out("artery_table_branch_cherry_pick", table, raw, len(raw)))

    def list_versions(self) -> list[dict[str, Any]]:
        """Every version there still is, oldest first, with the local time it was made at."""
        return [
            {"version": version, "timestamp": datetime.fromtimestamp(time / 1e6), "metadata": {}}
            for version, time in self._versions()["versions"]
        ]

    def checkout(self, version: int | str) -> None:
        """Shows the table as it was at a version, given by number or tag. It cannot be changed meanwhile.

        This is about this `Table` alone. `checkout_latest` goes back to the present.
        """
        target = self._latest.at(self._resolve(version))
        self._release_old()
        self._old = target

    def checkout_latest(self) -> None:
        """Shows the newest version again, and each one after it."""
        self._release_old()
        self._old = None

    def restore(self, version: int | str | None = None) -> None:
        """Makes the table what it was at `version`, or at the version checked out, as a new version."""
        if version is None:
            if self._old is None:
                raise InvalidInputError("you must run checkout before running restore")
            number = self._old.version
        else:
            number = self._resolve(version)
        with self._latest.use() as table:
            _native.call("artery_table_restore", table, number)
        self._release_old()
        self._old = None

    def _resolve(self, version: int | str) -> int:
        if isinstance(version, str):
            tags = self._versions()["tags"]
            if version not in tags:
                raise NotFoundError(f"version {version} no longer exists. Was it cleaned up?")
            return tags[version]
        if not isinstance(version, int) or version < 0:
            raise TypeError(f"a version is a number or the name of a tag, not {version!r}")
        return version

    def _versions(self) -> dict[str, Any]:
        with self._latest.use() as table:
            return _native.take_json(_native.call_out("artery_table_versions", table))

    def _tag(self, options: dict[str, Any]) -> None:
        raw = json.dumps(options).encode()
        with self._latest.use() as table:
            _native.call("artery_table_tag", table, raw, len(raw))

    def optimize(
        self, *, cleanup_older_than: timedelta | None = None, delete_unverified: bool = False, retrain: bool = False
    ) -> None:
        """Indexes the rows added since the last call. Until then searches scan them.

        Also removes old versions as `cleanup_old_versions` does, by default those older than 7 days. That
        comes first, so with `cleanup_older_than=timedelta(0)` it frees space before it needs any. The other
        arguments are LanceDB's and do nothing.
        """
        if cleanup_older_than is None:
            with self._shared.use() as table:
                _native.call("artery_table_optimize", table)
            return
        self.cleanup_old_versions(cleanup_older_than)
        with self._shared.use() as table:
            _native.call("artery_table_optimize_only", table)
        self.cleanup_old_versions(cleanup_older_than)

    def verify(self) -> None:
        """Reads the whole table and raises `CorruptError` if any stored byte is damaged.

        Searches do not check the rows and indexes they read, so they can return damaged ones.
        """
        with self._shared.use() as table:
            _native.call("artery_table_verify", table)

    def compact_files(self) -> None:
        """The same as `optimize`."""
        self.optimize()

    def cleanup_old_versions(
        self, older_than: timedelta | None = None, *, delete_unverified: bool = False
    ) -> CleanupStats:
        """Removes versions older than `older_than`, by default 7 days, and the files only they use.

        The newest and those with a tag stay. Writes between two calls of `optimize` share a file, and go
        once the last of them is that old. `delete_unverified` does nothing.
        """
        age = timedelta(days=7) if older_than is None else older_than
        with self._shared.use() as table:
            result = _native.call_out("artery_table_clean", table, max(age // timedelta(microseconds=1), 0))
        done = _native.take_json(result)
        return CleanupStats(done["bytes"], done["versions"])

    def create_index(
        self,
        metric: str | None = None,
        num_partitions: int | None = None,
        num_sub_vectors: int | None = None,
        vector_column_name: str | None = None,
        replace: bool = True,
        accelerator: str | None = None,
        index_cache_size: int | None = None,
        num_bits: int = 8,
        index_type: str | None = None,
        max_iterations: int = 50,
        sample_rate: int = 256,
        m: int = 20,
        ef_construction: int = 300,
        *,
        config: Any = None,
        encoding: str | None = None,
        filter_column: str | None = None,
        wait_timeout: timedelta | None = None,
        name: str | None = None,
    ) -> None:
        """Rebuilds the vector index, optionally with another metric or encoding.

        `metric` is `l2`, `cosine` or `dot`, and `encoding` is `f32`, `f16`, `i8` or `bit`. A column of
        uint8 vectors has `hamming` and `u8`, and no others. Left out,
        each keeps its value. LanceDB's newer form works too: `create_index("column", config=IvfPq())`,
        with a configuration from `arterydb.index`.

        `filter_column` names a column you often filter on with `=`. Vector searches with such a filter
        get faster, for about 60 bytes a row and a slower `optimize`. It stays on until you pass `""`.

        The other arguments are LanceDB's and do nothing: there is one kind of index per kind of column.
        """
        if metric in self.schema.names or config is not None:
            column = metric or vector_column_name
            if column is None:
                raise ValueError("create_index with a config needs a column")
            if not _arrow.is_vector(self._field(column).type):
                if isinstance(config, FTS):
                    self.create_fts_index(column, **vars(config))
                else:
                    self.create_scalar_index(column)
                return
            vector_column_name, metric = column, getattr(config, "distance_type", None)
        if metric is not None and metric.lower() not in METRICS:
            raise ValueError(f"{metric!r} is neither a column nor a metric ({', '.join(METRICS)})")
        options = {
            "column": vector_column_name,
            "metric": metric and metric.lower(),
            "encoding": encoding,
            "filter_column": filter_column,
        }
        self._build_index({k: v for k, v in options.items() if v is not None})

    def _build_index(self, options: dict[str, Any]) -> None:
        raw = json.dumps(options).encode()
        with self._shared.use() as table:
            _native.call("artery_table_create_index", table, raw, len(raw))

    def create_scalar_index(
        self,
        column: str,
        *,
        replace: bool = True,
        index_type: str = "BTREE",
        wait_timeout: timedelta | None = None,
        name: str | None = None,
    ) -> None:
        """Indexes new rows for filters. Every column is indexed, so this only checks the name."""
        self._field(column)
        self.optimize()

    def create_fts_index(
        self,
        field_names: str | list[str],
        *,
        replace: bool = False,
        use_tantivy: bool = False,
        with_position: bool = False,
        tokenizer_name: str | None = None,
        base_tokenizer: str = "simple",
        language: str = "English",
        max_token_length: int | None = 40,
        lower_case: bool = True,
        stem: bool | None = None,
        remove_stop_words: bool | None = None,
        custom_stop_words: list[str] | None = None,
        ascii_folding: bool = True,
        ngram_min_length: int = 3,
        ngram_max_length: int = 3,
        prefix_only: bool = False,
        analyzer: str | None = None,
        split_identifiers: bool | None = None,
        split_on_numerics: bool | None = None,
        preserve_original: bool | None = None,
        index_operators: bool | None = None,
        wait_timeout: timedelta | None = None,
        name: str | None = None,
    ) -> None:
        """Picks a string column for text search and says how to split its text.

        Text searches that name no column search the picked ones, or every string column while none is.
        Words are lower-cased, reduced to their stem in `language` and stripped of accents, and common ones
        like "the" are left out, unless you turn that off. `custom_stop_words` are left out in place of those of
        the language; as in LanceDB they are compared with words that are lower-cased and stemmed already, so
        it takes "run" to leave out "running". `with_position` stores where each word is, which searches for
        phrases need, and takes about 60% more room. Calling this again replaces the settings.

        `base_tokenizer` says what a word is. `simple`: a run of letters and digits. `whitespace`: what is
        between spaces. `raw`: the whole text. `ngram`: every `ngram_min_length` to `ngram_max_length`
        characters, to find parts of words, or with `prefix_only` those the text starts with. `code`: a name
        in a program. With `split_identifiers`, `parseHTTP2` is also `parse`, `HTTP` and, unless
        `split_on_numerics` is off, `2`; `preserve_original=False` leaves the whole name out.
        `index_operators` makes words of operators like `->`. `ngram` and `code` keep stems and stop words
        out unless you turn them on. `icu`: words by Unicode's rules, and by dictionaries for Chinese,
        Japanese, Thai, Lao, Khmer and Burmese, less the stop words of every language. `icu/split` cuts
        those again at everything but letters and digits.

        Warns about a tokenizer ArteryDB does not have, such as `jieba/default`, because searches will find other
        rows than in LanceDB.
        """
        columns = [field_names] if isinstance(field_names, str) else field_names
        for column in columns:
            if not pa.types.is_string(self._field(column).type):
                raise InvalidInputError(f"'{column}' is not a string column")
        rules = text_rules(
            base_tokenizer if tokenizer_name in (None, "default") else tokenizer_name,
            language,
            max_token_length,
            lower_case=lower_case,
            stem=stem,
            remove_stop_words=remove_stop_words,
            custom_stop_words=custom_stop_words,
            with_position=with_position,
            ascii_folding=ascii_folding,
            ngram_min_length=ngram_min_length,
            ngram_max_length=ngram_max_length,
            prefix_only=prefix_only,
            analyzer=analyzer,
            split_identifiers=split_identifiers,
            split_on_numerics=split_on_numerics,
            preserve_original=preserve_original,
            index_operators=index_operators,
        )
        for column in columns:
            self._build_index({"column": column, "text": rules})

    def _index_stats_raw(self, table: int, index_name: str) -> dict[str, Any] | None:
        result = _native.call_out("artery_table_index_stats", table, *_native.text(index_name))
        data = _native.take_json(result)
        return data if data.get("found") else None

    def index_stats(self, index_name: str) -> IndexStatistics | None:
        """Statistics for an index by name (or column name), or `None` if it does not exist."""
        with self._shared.use() as table:
            data = self._index_stats_raw(table, index_name)
        if data is None:
            return None
        return IndexStatistics(
            num_indexed_rows=data["num_indexed_rows"],
            num_unindexed_rows=data["num_unindexed_rows"],
            index_type=data["index_type"],
            distance_type=data["distance_type"],
            num_indices=data["num_indices"],
        )

    def list_indices(self) -> list[IndexConfig]:
        """One index for each column but uint64, bytes, structs, maps, and lists of those or of fractions: a column
        is indexed whether asked for or not."""

        def kind(type: pa.DataType) -> str:
            return "Graph" if _arrow.is_vector(type) else "FTS" if pa.types.is_string(type) else "LabelList" if _arrow.is_list(type) else "BTree"

        schema = self.schema
        indices: list[IndexConfig] = []
        with self._shared.use() as table:
            for field in schema:
                if _arrow.is_unindexed(field.type):
                    continue
                name = f"{field.name}_idx"
                stats = self._index_stats_raw(table, name)
                indices.append(
                    IndexConfig(
                        name,
                        kind(field.type),
                        [field.name],
                        num_indexed_rows=None if stats is None else stats["num_indexed_rows"],
                        num_unindexed_rows=None if stats is None else stats["num_unindexed_rows"],
                        num_segments=None if stats is None else stats["num_indices"],
                    )
                )
        return indices

    def wait_for_index(self, index_names: Any = None, timeout: timedelta | None = None) -> None:
        """Returns at once: indexes are ready when the call that builds them returns."""

    def _field(self, name: str) -> pa.Field:
        schema = self.schema
        if name not in schema.names:
            raise InvalidInputError(f"there is no column '{name}'; the columns are {', '.join(schema.names)}")
        return schema.field(name)

    def close(self) -> None:
        """Closes the table for every user in this process. Using it again reopens it."""
        try:
            self._release_old()
        finally:
            self._latest.close()

    def search(
        self,
        query: Any = None,
        vector_column_name: str | None = None,
        query_type: str = "auto",
        fts_columns: str | list[str] | None = None,
        *,
        operator: str | None = None,
    ) -> QueryBuilder:
        """Starts a search: by vector, by text, by both, or over all rows if `query` is `None`.

        `query_type` is `vector`, `fts`, `hybrid`, or `auto`, which takes a string as text and
        anything else as a vector. A hybrid search takes both parts from the builder:
        `table.search(query_type="hybrid").vector(v).text("words")`.

        Text is a string, whose words are looked for, or as a phrase if it is in double quotes, or a query of
        `arterydb.query` such as `MatchQuery("puppy", fuzziness=1)`. With several `fts_columns` a row has the
        score of its best one. `operator="AND"` finds only rows with all words of a string.
        """
        return QueryBuilder(self, query, vector_column_name, query_type, fts_columns, operator)

    def head(self, n: int = 5) -> pa.Table:
        return self.search().limit(n).to_arrow() if n > 0 else self.schema.empty_table()

    def to_arrow(self) -> pa.Table:
        return self.search().to_arrow()

    def to_pandas(self) -> Any:
        return self.to_arrow().to_pandas()

    def _search(self, query: bytes, vector: array | None, row_id: bool) -> pa.Table:
        with self._shared.use() as table:
            return _native.search(table, query, vector, row_id)

    def _search_many(self, query: bytes, vectors: list[array]) -> pa.Table:
        """The rows found for each vector, looked for on all cores, as one chunk for each."""

        def run(part: list[array]) -> pa.Table:
            together = array("f")
            for vector in part:
                together += vector
            with self._shared.use() as table:
                return _native.search_many(table, query, together, len(part[0]))

        return pa.concat_tables(_threads.in_parts(run, vectors))

    def __len__(self) -> int:
        return self.count_rows()

    def __repr__(self) -> str:
        return f"Table(name={self.name!r}, db={self._db!r})"
