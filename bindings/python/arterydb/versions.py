"""Versions of a table: what each write returns, going back, and tags."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .exceptions import NotFoundError

if TYPE_CHECKING:
    from .table import Table


@dataclass(frozen=True)
class AddResult:
    version: int


@dataclass(frozen=True)
class DeleteResult:
    num_deleted_rows: int
    version: int


@dataclass(frozen=True)
class UpdateResult:
    rows_updated: int
    version: int


@dataclass(frozen=True)
class AddColumnsResult:
    version: int


@dataclass(frozen=True)
class AlterColumnsResult:
    version: int


@dataclass(frozen=True)
class DropColumnsResult:
    version: int


@dataclass(frozen=True)
class CleanupStats:
    """What `Table.cleanup_old_versions` removed."""

    bytes_removed: int
    old_versions: int


class Tags:
    """Names for versions, from `Table.tags`. A version with a name is never cleaned up."""

    def __init__(self, table: "Table"):
        self._table = table

    def list(self) -> dict[str, dict[str, int]]:
        """Every tag, as `{"name": {"version": 3}}`."""
        return {name: {"version": version} for name, version in self._table._versions()["tags"].items()}

    def get_version(self, tag: str) -> int:
        tags = self._table._versions()["tags"]
        if tag not in tags:
            raise NotFoundError(f"there is no version named {tag!r}")
        return tags[tag]

    def create(self, tag: str, version: int | None = None) -> None:
        """Names `version`, or the one the table shows. Fails if the name is taken."""
        self._table._tag({"tag": tag, "version": self._table.version if version is None else version})

    def update(self, tag: str, version: int) -> None:
        """Moves a tag to another version."""
        self._table._tag({"tag": tag, "version": version, "move": True})

    def delete(self, tag: str) -> None:
        self._table._tag({"tag": tag})
