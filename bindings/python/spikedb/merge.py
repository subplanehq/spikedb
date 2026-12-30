"""`Table.merge_insert`: rows matched to the ones in the table by key, then updated, added or deleted."""

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from .exceptions import InvalidInputError

if TYPE_CHECKING:
    from .table import Table


@dataclass(frozen=True)
class MergeResult:
    num_updated_rows: int
    num_inserted_rows: int
    num_deleted_rows: int
    version: int


class MergeInsertBuilder:
    """Says what to do with rows that match and rows that do not; `execute` does it, all in one step.

    A row matches if every column in `on` is equal. Nulls match nothing.
    """

    def __init__(self, table: "Table", on: str | list[str]):
        self._table = table
        self._on = [on] if isinstance(on, str) else list(on)
        self._options: dict[str, Any] = {}

    def when_matched_update_all(self, *, where: str | None = None) -> "MergeInsertBuilder":
        """Replaces rows that match, except in columns the new rows lack.

        `where` limits which: it calls the stored row `target` and the new one `source`, as in
        `"target.version < source.version"`.
        """
        self._options["update"] = True
        self._options["update_where"] = where or ""
        return self

    def when_not_matched_insert_all(self) -> "MergeInsertBuilder":
        """Adds new rows that match nothing in the table."""
        self._options["insert"] = True
        return self

    def when_not_matched_by_source_delete(self, condition: str | None = None) -> "MergeInsertBuilder":
        """Deletes rows of the table that no new row matches, or those of them matching `condition`."""
        self._options["delete"] = True
        self._options["delete_where"] = condition or ""
        return self

    def use_index(self, use_index: bool) -> "MergeInsertBuilder":
        """Does nothing: whether an index is worth using is worked out from the number of rows."""
        return self

    def execute(
        self, new_data: Any, on_bad_vectors: str = "error", fill_value: float = 0.0, timeout: timedelta | None = None
    ) -> MergeResult:
        """Merges `new_data`, given in any form `Table.add` takes. `timeout` does nothing."""
        if not self._on:
            raise InvalidInputError("merge_insert needs at least one column to match rows by")
        if not self._options:
            raise InvalidInputError("merge_insert needs at least one of its when_ methods, or it changes nothing")
        options = json.dumps({"on": self._on, **self._options}).encode()
        return self._table._merge(options, new_data, on_bad_vectors, fill_value)
