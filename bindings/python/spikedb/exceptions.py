"""Failures SpikeDB reports, one class per `spike.core.Error` case.

Where LanceDB raises `ValueError` for the same mistake, the class here is a `ValueError` too, so
existing `except` clauses keep working.
"""


class SpikeError(Exception):
    """Any failure reported by the SpikeDB library."""


class InvalidInputError(SpikeError, ValueError):
    """An unusable option, name or batch of rows."""


class DimensionError(SpikeError, ValueError):
    """A vector whose length is not the column's."""


class FilterError(SpikeError, ValueError):
    """A `where` expression that does not parse or names a missing column."""


class NotFoundError(SpikeError, ValueError):
    """No such table or column."""


class AlreadyExistsError(SpikeError, ValueError):
    """The table exists already."""


class CorruptError(SpikeError):
    """Stored bytes failed validation."""


class VersionError(SpikeError):
    """The files were written by a newer SpikeDB."""


class StorageError(SpikeError, OSError):
    """Reading or writing a file failed."""


class LockedError(SpikeError, OSError):
    """Another process has the table open for writing."""


class PoisonedError(SpikeError):
    """An earlier write failed part way. Open the table again."""


class UnsupportedError(SpikeError, NotImplementedError):
    """The library does not build this feature yet."""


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
