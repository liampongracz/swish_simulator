"""Opening the database file: one program at a time, each for a short visit.

DuckDB lets one program hold the file open, so every program takes a lock file first and waits its
turn. This module only opens the file. ``door.visit`` is what the rest of swish calls.
"""

import fcntl
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from swish.common import Paths
from swish.db import queries
from swish.db.errors import DatabaseError

_log = logging.getLogger(__name__)

# A visit is one small piece of work. Longer visits and longer waits are logged.
SLOW_VISIT_SECONDS = 5.0
LONG_WAIT_SECONDS = 30.0

# Every extension swish uses is built into DuckDB. It must never fetch one from the network mid-job.
_CONFIG: dict[str, str | bool | int | float | list[str]] = {"autoinstall_known_extensions": False}

# Threads of one program take turns here; programs take turns on the lock file.
_registry = threading.Lock()
_thread_locks: dict[Path, threading.Lock] = {}
_owners: dict[Path, int] = {}


@contextmanager
def take_turn(lock_file: Path) -> Iterator[None]:
    """Hold the lock file until the block ends. A second program or thread waits here."""
    key = lock_file.resolve()
    me = threading.get_ident()
    if _owners.get(key) == me:
        raise DatabaseError(
            "The database is already open in this program. Finish one visit before starting another."
        )
    with _registry:
        thread_lock = _thread_locks.setdefault(key, threading.Lock())
    started = time.monotonic()
    with thread_lock, lock_file.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        waited = time.monotonic() - started
        if waited > LONG_WAIT_SECONDS:
            _log.warning("Waited %.1f seconds for the database at %s.", waited, lock_file.parent)
        _owners[key] = me
        try:
            yield
        finally:
            del _owners[key]
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def connect(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open this environment's database for one visit, without checking its schema."""
    # The write guard: a program in dev can't open the live database, and the other way round.
    file = paths.writable(paths.database_file)
    if not file.parent.is_dir():
        raise DatabaseError(f"The folder {file.parent} doesn't exist. Run `swish doctor` to create it.")
    with take_turn(paths.database_lock_file):
        opened = time.monotonic()
        try:
            connection = duckdb.connect(str(file), config=_CONFIG)
        except duckdb.IOException as error:
            raise DatabaseError(
                f"The database at {file} can't be opened. Another program may have it open without going "
                "through swish, such as the DuckDB shell or a database viewer. Close it and try again. "
                f"To look at the database, use `swish db view`, which opens a copy. {error}"
            ) from error
        try:
            connection.execute(queries.SET_UTC)
            yield connection
        finally:
            connection.close()
            held = time.monotonic() - opened
            if held > SLOW_VISIT_SECONDS:
                _log.warning("A visit to the database at %s took %.1f seconds.", file, held)


@contextmanager
def transaction(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run the block as one transaction: all of it is kept, or on an error none of it."""
    connection.begin()
    try:
        yield
    except BaseException:
        connection.rollback()
        raise
    connection.commit()
