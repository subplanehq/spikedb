"""Failures ArteryDB reports, one class per `artery.core.Error` case.

Where LanceDB raises `ValueError` for the same mistake, the class here is a `ValueError` too, so
existing `except` clauses keep working.
"""


class ArteryError(Exception):
    """Any failure reported by the ArteryDB library."""


class InvalidInputError(ArteryError, ValueError):
    """An unusable option, name or batch of rows."""


class DimensionError(ArteryError, ValueError):
    """A vector whose length is not the column's."""


class FilterError(ArteryError, ValueError):
    """A `where` expression that does not parse or names a missing column."""


class NotFoundError(ArteryError, ValueError):
    """No such table or column."""


class AlreadyExistsError(ArteryError, ValueError):
    """The table exists already."""


class CorruptError(ArteryError):
    """Stored bytes failed validation."""


class VersionError(ArteryError):
    """The files were written by a newer ArteryDB."""


class StorageError(ArteryError, OSError):
    """Reading or writing a file failed."""


class LockedError(ArteryError, OSError):
    """Another process has the table open for writing."""


class PoisonedError(ArteryError):
    """An earlier write failed part way. Open the table again."""


class UnsupportedError(ArteryError, NotImplementedError):
    """The library does not build this feature yet."""


# Status codes are permanent; see `Error.code` in pkg/core/error.blood.
BY_CODE = {
    1: InvalidInputError,
    2: DimensionError,
    3: FilterError,
    4: NotFoundError,
    5: AlreadyExistsError,
    6: CorruptError,
    7: VersionError,
    8: StorageError,
    9: LockedError,
    10: PoisonedError,
    11: UnsupportedError,
}
