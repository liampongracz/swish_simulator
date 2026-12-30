"""Copies of a database file, made while no program is part way through a write.

``copy_database`` is the plain copy, which can read another environment's database. The **working copy**
is the one long readers use: backtests, model fits, the UI's history pages and notebooks open it
read-only, as many at once as they like, for as long as they like. DuckDB lets a program that only reads
shut out every writer, so none of them may open the live file itself.

A **snapshot** is a copy for one reader that needs the database as it is this minute: the run lane, which
reads for seconds to build a game's features.
"""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from swish.common import Paths, clone_file
from swish.db import queries
from swish.db.connection import config, take_turn
from swish.db.errors import DatabaseError, MigrationError
from swish.db.migrations import applied_migrations, check_current, pending_migrations, read_migrations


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


def _remove(file: Path) -> None:
    file.unlink(missing_ok=True)
    _wal(file).unlink(missing_ok=True)


def _copy_in_turn(paths: Paths, target: Path) -> None:
    """Copy this environment's database to ``target`` in one turn at the lock file, as a file that can
    be opened only for reading."""
    if not paths.database_file.is_file():
        raise DatabaseError(
            f"There is no {paths.environment.value} database at {paths.database_file} yet. "
            "Run `swish db migrate`."
        )
    _remove(target)
    with take_turn(paths.database_lock_file):
        _copy(paths.database_file, target)
    if _wal(target).is_file():
        # A program that stopped part way left changes beside the database. A copy opened only for
        # reading can't fold them in, so that is done once here.
        duckdb.connect(str(target), config=config()).close()
        _wal(target).unlink(missing_ok=True)


def refresh_working_copy(paths: Paths) -> Path:
    """Replace this environment's working copy with a copy of the database as it is now.

    The copy is taken in one turn at the lock file, which on the Mac's file system takes moments
    whatever the size, and then swapped in whole. A reader that has the old copy open keeps reading
    it undisturbed, and the next one to open gets the new copy. Don't call this inside a visit.
    """
    target = paths.writable(paths.database_working_file)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        _copy_in_turn(paths, temporary)
        temporary.replace(target)
    finally:
        _remove(temporary)
    return target


@contextmanager
def read_snapshot(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a copy of the database as it is now for reading, for as long as the block lasts.

    It takes one turn at the lock file, for the moments a clone takes, and keeps nobody waiting while
    it is read. The copy is deleted at the end of the block. It is made under one name, so that what a
    program that was stopped left behind is cleared by the next, and only one program at a time may
    call this: the run queue's job, which holds the queue's lock. Don't call it inside a visit.

    Like a visit, it is refused if the database hasn't had exactly this checkout's migrations applied.
    """
    target = paths.writable(paths.database_snapshot_file)
    try:
        _copy_in_turn(paths, target)
        with duckdb.connect(str(target), read_only=True, config=config()) as connection:
            connection.execute(queries.SET_UTC)
            check_current(connection, paths)
            yield connection
    finally:
        _remove(target)


@contextmanager
def read_copy(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open the working copy for reading, for as long as the block lasts.

    It never waits and never keeps anyone waiting. ``paths`` may be another environment's, taken from
    ``Paths.for_reading``, which is how a backtest in dev reads the live system's history. What the copy
    lacks is anything loaded since it was made, which is each morning and after each deploy.

    DuckDB keeps one open file for each path in a program. A program that opens the copy again while it
    still has a reader open is given the copy that reader has, even if a fresh one has been swapped in.
    A program that runs for days, such as the UI, closes its readers to pick up the new copy.
    """
    file = paths.database_working_file
    if not file.is_file():
        raise DatabaseError(
            f"There is no working copy of the {paths.environment.value} database at {file} yet. "
            "Run `swish db copy` to make one."
        )
    try:
        connection = duckdb.connect(str(file), read_only=True, config=config())
    except duckdb.IOException as error:
        raise DatabaseError(f"The working copy at {file} can't be opened. {error}") from error
    try:
        connection.execute(queries.SET_UTC)
        pending = pending_migrations(read_migrations(paths.migrations_dir), applied_migrations(connection))
        if pending:
            names = ", ".join(migration.name for migration in pending)
            raise MigrationError(
                f"The working copy at {file} is behind this code. It lacks: {names}. "
                "Run `swish db migrate` if the database lacks them too, then `swish db copy`."
            )
        yield connection
    finally:
        connection.close()
