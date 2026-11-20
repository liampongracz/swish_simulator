"""A copy of a database file, made while no program is part way through a write."""

import fcntl
from pathlib import Path

from swish.common import Paths, clone_file


def _wal(file: Path) -> Path:
    """The file beside a database where DuckDB keeps changes it hasn't yet folded into it."""
    return file.with_name(f"{file.name}.wal")


def _copy(source: Path, target: Path) -> None:
    clone_file(source, target)
    # A program that stopped part way leaves its last changes here, so they come too.
    if _wal(source).is_file():
        clone_file(_wal(source), _wal(target))


def copy_database(source: Paths, target: Path) -> bool:
    """Copy the database of ``source`` to ``target``. Returns False when there is no database to copy.

    ``source`` may be another environment's paths, taken from ``Paths.for_reading``: the copy only
    reads there. It waits its turn at the lock file like any visit, so the copy is never taken part way
    through a write, and it holds the lock only while the file is cloned. The caller checks ``target``
    with its own ``Paths.writable``.
    """
    if not source.database_file.is_file():
        return False
    try:
        # The lock is taken on a file opened for reading, so nothing is written on the source's side.
        handle = source.database_lock_file.open("r")
    except FileNotFoundError:
        # No program has opened this database through swish, so none can be part way through a write.
        _copy(source.database_file, target)
        return True
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            _copy(source.database_file, target)
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    return True
