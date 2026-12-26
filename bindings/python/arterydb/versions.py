"""Versions of a table: what each write returns, going back, and tags."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from typing import Any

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


def _validate_branch_source(
    from_ref: str | None, from_version: int | None, from_tag: str | None
) -> None:
    if from_tag is None:
        return
    conflicts = [name for name, value in (("from_ref", from_ref), ("from_version", from_version)) if value is not None]
    if conflicts:
        raise ValueError("from_tag cannot be combined with " + " or ".join(conflicts) + "; pass only one source")


class Branches:
    """Branches of a table, from `Table.branches`: copy-on-write forks that share segments."""

    def __init__(self, table: "Table"):
        self._table = table

    def list(self) -> dict[str, dict[str, Any]]:
        """Every branch but main, mapping name to `parent_branch`, `parent_version` and `manifest_size`."""
        return self._table._branch_list()

    def create(
        self,
        name: str,
        from_ref: str | None = None,
        from_version: int | None = None,
        *,
        from_tag: str | None = None,
    ) -> "Table":
        """Creates a branch forked from `from_ref` at `from_version` or `from_tag`, and returns its handle."""
        _validate_branch_source(from_ref, from_version, from_tag)
        if from_ref == "main":
            from_ref = None
        return self._table._branch_create(name, from_ref, from_version, from_tag)

    def checkout(self, name: str, version: int | None = None) -> "Table":
        """Returns a handle scoped to branch `name`, pinned read-only when `version` is given."""
        return self._table._branch_checkout(name, version)

    def delete(self, name: str) -> None:
        """Deletes a branch."""
        self._table._branch_delete(name)

    def diff(self, from_branch: str) -> dict[str, Any]:
        """Diffs a branch against its fork point and main."""
        return self._table._branch_diff(from_branch)

    def cherry_pick(self, from_branch: str, dry_run: bool = False) -> dict[str, Any]:
        """Cherry-picks a branch onto main, or previews it with `dry_run=True`."""
        return self._table._branch_cherry_pick(from_branch, dry_run)
