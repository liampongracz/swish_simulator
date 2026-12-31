"""Copies of a database file, made while no program is part way through a write.

``copy_database`` is the plain copy, which can read another environment's database. The **working copy**
is the one long readers use: backtests, model fits, the UI's history pages and notebooks open it
read-only, as many at once as they like, for as long as they like. DuckDB lets a program that only reads
shut out every writer, so none of them may open the live file itself.

A **snapshot** is a copy for one reader that needs the database as it is this minute: the run lane, which
reads for seconds to build a game's features, and the weekly export, which reads every table.
"""

import fcntl
import itertools
import os
import re
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from swish.common import Paths, clone_file, is_running
from swish.db import queries
from swish.db.connection import config, record_turn, refuse_a_second_turn, take_turn
from swish.db.errors import DatabaseError, MigrationError
from swish.db.migrations import applied_migrations, check_current, pending_migrations, read_migrations

# A snapshot or a working copy that isn't finished, by its name, or what is kept beside one while it is
# made and read. A snapshot made before each had a name of its own has no process ID in it.
_LEFT_OVER = re.compile(
    r"(?:swish\.snapshot\.(?:(?P<reader>\d+)\.\d+\.)?duckdb|swish\.working\.duckdb\.(?P<maker>\d+)\.(?:\d+\.)?tmp)"
    r"(?:\.wal|\.tmp)?(?:\.[0-9a-f]+\.part)?"
)
# The number of each copy this program makes.
_numbers = itertools.count(1)

# Which file a path led to: when it was made, in nanoseconds, and what the disk knows it by.
type Version = tuple[int, int]

# The working copies this program has open: which file it was when the first of its readers opened it, and
# how many readers have it now. Each is under its path with any links followed, as DuckDB keeps them.
_open_copies: dict[Path, tuple[Version, int]] = {}
_opening = threading.Lock()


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

    A database already at ``target`` is replaced, with the changes DuckDB kept beside it: left there, they
    would be folded into the new copy, which they don't belong to.
    """
    if not source.database_file.is_file():
        return False
    if target.exists() and target.samefile(source.database_file):
        raise DatabaseError(f"{target} is the database itself, so it can't be replaced with a copy of it.")
    # The lock below is this function's own, so it can't tell that this very thread has the database open.
    refuse_a_second_turn(source.database_lock_file)
    remove_copy(target)
    if not source.database_lock_file.exists():
        # No program has opened this database through swish, so none can be part way through a write.
        _copy(source.database_file, target)
        if not source.database_lock_file.exists():
            return True
        # One opened it for the first time meanwhile, so the copy may be of half a write.
        remove_copy(target)
    # The lock is taken on a file opened for reading, so nothing is written on the source's side.
    with source.database_lock_file.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            _copy(source.database_file, target)
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    return True


def remove_copy(file: Path) -> None:
    """Delete a copy of the database, with the changes DuckDB kept beside it."""
    file.unlink(missing_ok=True)
    _wal(file).unlink(missing_ok=True)


def copy_in_turn(paths: Paths, target: Path) -> None:
    """Copy this environment's database to ``target`` in one turn at the lock file, as a file that can
    be opened only for reading."""
    if not paths.database_file.is_file():
        raise DatabaseError(
            f"There is no {paths.environment.value} database at {paths.database_file} yet. "
            "Run `swish db migrate`."
        )
    remove_copy(target)
    with take_turn(paths.database_lock_file) as turn:
        began = time.monotonic()
        _copy(paths.database_file, target)
        held = time.monotonic() - began
    record_turn(paths, turn, held)
    if _wal(target).is_file():
        # A program that stopped part way left changes beside the database. A copy opened only for
        # reading can't fold them in, so that is done once here. Closing the file would do it too, but
        # says nothing if it can't.
        try:
            with duckdb.connect(str(target), config=config()) as connection:
                connection.execute(queries.CHECKPOINT)
        except duckdb.Error as error:
            raise DatabaseError(f"The changes kept beside the database can't be read: {error}") from error
        _wal(target).unlink(missing_ok=True)


def refresh_working_copy(paths: Paths) -> Path:
    """Replace this environment's working copy with a copy of the database as it is now.

    The copy is taken in one turn at the lock file, which on the Mac's file system takes moments
    whatever the size, and then swapped in whole. A reader that has the old copy open keeps reading
    it undisturbed, and the next one to open gets the new copy. Don't call this inside a visit.
    """
    target = paths.writable(paths.database_working_file)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.{next(_numbers)}.tmp")
    _clear_left_over(paths)
    try:
        copy_in_turn(paths, temporary)
        # A clone has the time of the file it was made from. This one is to say when it was made.
        os.utime(temporary)
        temporary.replace(target)
    finally:
        remove_copy(temporary)
    return target


def _clear_left_over(paths: Paths) -> None:
    """Delete the unfinished copies and the snapshots of programs that were stopped before they could."""
    for each in paths.db.glob("swish.*.duckdb*"):
        name = _LEFT_OVER.fullmatch(each.name)
        if name is None:
            continue
        pid = name["reader"] or name["maker"]
        if pid is not None and is_running(int(pid)):
            continue
        if each.is_dir():
            shutil.rmtree(each, ignore_errors=True)
        else:
            each.unlink(missing_ok=True)


@contextmanager
def read_snapshot(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a copy of the database as it is now for reading, for as long as the block lasts.

    It takes one turn at the lock file, for the moments a clone takes, and keeps nobody waiting while
    it is read. Every call makes a copy of its own, so any number of them may be open at once. The copy
    is deleted at the end of the block, and one that a stopped program left behind is deleted by the
    next call. Don't call this inside a visit.

    Like a visit, it is refused if the database hasn't had exactly this checkout's migrations applied.
    """
    target = paths.writable(paths.database_snapshot_file(os.getpid(), next(_numbers)))
    _clear_left_over(paths)
    try:
        copy_in_turn(paths, target)
        try:
            connection = duckdb.connect(str(target), read_only=True, config=config())
        except duckdb.IOException as error:
            raise DatabaseError(f"The copy of the database at {target} can't be opened. {error}") from error
        with connection:
            connection.execute(queries.SET_UTC)
            check_current(connection, paths)
            yield connection
    finally:
        remove_copy(target)


def _version(file: Path) -> Version | None:
    try:
        found = file.stat()
    except FileNotFoundError:
        return None
    return found.st_mtime_ns, found.st_ino


def newest_copy(paths: Paths) -> Version | None:
    """Which working copy is there now. None if there is none yet."""
    return _version(paths.database_working_file)


def copy_being_read(paths: Paths) -> Version | None:
    """Which working copy this program's readers have, which can be an older one than is there now. None
    if it has none open. Asked inside ``read_copy``, it says which copy that reader was given."""
    with _opening:
        found = _open_copies.get(paths.database_working_file.resolve())
    return None if found is None else found[0]


def _open_copy(file: Path) -> duckdb.DuckDBPyConnection:
    """Open the working copy, and note which file that is if this program has no other reader of it."""
    with _opening:
        while True:
            version, readers = _open_copies.get(file, (_version(file), 0))
            connection = duckdb.connect(str(file), read_only=True, config=config())
            if version is not None and (readers or _version(file) == version):
                _open_copies[file] = (version, readers + 1)
                return connection
            # A fresh copy was swapped in between the look at the file and its opening.
            connection.close()


def _close_copy(file: Path, connection: duckdb.DuckDBPyConnection) -> None:
    """Close a reader of the working copy. It isn't counted any more, even if closing it fails: counted for
    ever, it would have every later reader taken for one of the old copy."""
    with _opening:
        try:
            connection.close()
        finally:
            version, readers = _open_copies.pop(file)
            if readers > 1:
                _open_copies[file] = (version, readers - 1)


@contextmanager
def read_copy(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open the working copy for reading, for as long as the block lasts.

    It never waits and never keeps anyone waiting. ``paths`` may be another environment's, taken from
    ``Paths.for_reading``, which is how a backtest in dev reads the live system's history. What the copy
    lacks is anything loaded since it was made, which is each morning and after each deploy.

    DuckDB keeps one open file for each path in a program. A program that opens the copy again while it
    still has a reader open is given the copy that reader has, even if a fresh one has been swapped in.
    A program that runs for days, such as the UI, closes its readers to pick up the new copy, and
    ``copy_being_read`` says which one a reader was given.
    """
    file = paths.database_working_file
    if not file.is_file():
        raise DatabaseError(
            f"There is no working copy of the {paths.environment.value} database at {file} yet. "
            "Run `swish db copy` to make one."
        )
    opened = file.resolve()
    try:
        connection = _open_copy(opened)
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
        _close_copy(opened, connection)
