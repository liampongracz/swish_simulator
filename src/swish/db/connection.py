"""Opening the database file: one program at a time, each for a short visit.

DuckDB lets one program hold the file open, so every program takes a lock file first and waits its
turn. This module only opens the file. ``door.visit`` is what the rest of swish calls.
"""

import fcntl
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO

import duckdb

from swish.common import Paths
from swish.db import queries, visit_log
from swish.db.errors import DatabaseBusyError, DatabaseError

_log = logging.getLogger(__name__)

# A visit is one small piece of work. A longer one is written down, because others waited behind it.
SLOW_VISIT_SECONDS = 5.0
# A wait this long is written down. Shorter ones are the ordinary taking of turns.
RECORD_WAIT_SECONDS = 1.0
# A wait this long is also sent to the program's log, with the name of the program that was waited for.
LONG_WAIT_SECONDS = 30.0
# How often a visit that will only wait so long looks again whether the lock is free.
RETRY_SECONDS = 0.05

# How every connection swish opens is set up.
#
# Every extension swish uses is built into DuckDB. It must never fetch one from the network mid-job.
#
# DuckDB 2.0.0 works out a part of a statement once when the statement uses it twice, and can then
# hand one use a column that belongs to the other. A view that joins a table twice, read by the two
# halves of a UNION ALL, gave the away team the home team's rest days: a wrong answer with no error,
# and only for some sizes of table. That step is switched off, which costs a little time on such
# statements and nothing else. tests/db/test_door.py has the statement, and fails for as long as the
# step is wrong, which is how we will know a later DuckDB has put it right.
CONFIG: dict[str, str | bool | int | float | list[str]] = {
    "autoinstall_known_extensions": False,
    "disabled_optimizers": "common_subplan",
}


# Set to a count of threads, DuckDB uses that many in every connection swish opens. The tests set it
# to 1. Unset, DuckDB uses its own count, one thread for each core.
THREADS_VARIABLE = "SWISH_DB_THREADS"


def config() -> dict[str, str | bool | int | float | list[str]]:
    """How a connection swish opens is set up: ``CONFIG``, with the count of threads if one is set.

    The tests run on every core at once, one worker for each, and DuckDB would start a thread for
    each core in every worker: eight workers with eight threads each, taking turns on eight cores.
    A test's tables are far too small to gain from a second thread, so ``tests/conftest.py`` sets
    the variable to 1 for the whole run.

    The count goes by the variable and not by the test environment, because a deploy rehearses
    the migrations in the test environment, on a copy of the live database. The rehearsal has
    every core, as the live copy will.
    """
    asked = os.environ.get(THREADS_VARIABLE, "")
    if not asked:
        return CONFIG
    if not asked.isdecimal() or int(asked) < 1:
        raise DatabaseError(
            f'{THREADS_VARIABLE} is "{asked}". It is the number of threads DuckDB may use, 1 or more. '
            "Unset it to let DuckDB use one for each core."
        )
    return {**CONFIG, "threads": int(asked)}


# Threads of one program take turns here; programs take turns on the lock file.
_registry = threading.Lock()
_thread_locks: dict[Path, threading.Lock] = {}
_owners: dict[Path, int] = {}


@dataclass
class Turn:
    """One turn at a lock file: how long it waited, and for whom."""

    waited: float = 0.0
    # What the program that held the lock said about itself, if this turn had to wait for one.
    waited_for: str | None = None


def _holder_note(lock_file: Path) -> str | None:
    """What the program holding the lock wrote about itself as it took it."""
    try:
        return lock_file.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _wait(take: Callable[[], bool], deadline: float) -> bool:
    """Try to take a lock until a moment on the monotonic clock. Returns whether it was taken."""
    while not take():
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(RETRY_SECONDS, left))
    return True


def _try_flock(handle: IO[str]) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def refuse_a_second_turn(lock_file: Path) -> None:
    """Raise if this thread already has its turn at the lock file. Waiting for another would never end."""
    if _owners.get(lock_file.resolve()) == threading.get_ident():
        raise DatabaseError(
            "The database is already open in this program. Finish one visit before starting another."
        )


def _write_note(handle: IO[str], text: str) -> None:
    """Put a note in the lock file, in place of the last one. It only helps a program that waits, so a
    disk without room for it stops nobody."""
    with suppress(OSError):
        os.ftruncate(handle.fileno(), 0)
        os.write(handle.fileno(), text.encode("utf-8"))


@contextmanager
def take_turn(lock_file: Path, timeout: float | None = None) -> Iterator[Turn]:
    """Hold the lock file until the block ends. A second program or thread waits here.

    The program that gets the lock writes in the file who it is, and takes that out at the end. A program
    that has to wait reads it first, so a long wait can name the program that caused it.

    With no ``timeout`` it waits for as long as it takes, which is what a job wants. A page someone is
    looking at gives the seconds it can wait, for another thread and another program together, and
    gets DatabaseBusyError once they have passed.
    """
    refuse_a_second_turn(lock_file)
    key = lock_file.resolve()
    me = threading.get_ident()
    with _registry:
        thread_lock = _thread_locks.setdefault(key, threading.Lock())
    turn = Turn()
    started = time.monotonic()
    if not thread_lock.acquire(blocking=False):
        turn.waited_for = "another thread of this program"
        if not thread_lock.acquire(timeout=-1 if timeout is None else max(timeout, 0.0)):
            raise DatabaseBusyError(time.monotonic() - started, turn.waited_for)
    try:
        with lock_file.open("a") as handle:
            if not _try_flock(handle):
                turn.waited_for = _holder_note(lock_file)
                if timeout is None:
                    fcntl.flock(handle, fcntl.LOCK_EX)
                elif not _wait(lambda: _try_flock(handle), started + timeout):
                    # The lock may have passed to another program since. The one that has it now is
                    # the one to name.
                    raise DatabaseBusyError(time.monotonic() - started, _holder_note(lock_file))
            turn.waited = time.monotonic() - started
            _write_note(handle, f"{visit_log.this_visitor()} (process {os.getpid()})\n")
            _owners[key] = me
            try:
                yield turn
            finally:
                del _owners[key]
                _write_note(handle, "")
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        thread_lock.release()


@contextmanager
def connect(paths: Paths, timeout: float | None = None) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open this environment's database for one visit, without checking its schema. ``timeout`` is how
    many seconds to wait for a turn, as ``take_turn`` has it. A visit that gives up is written down
    with the others that waited long."""
    # The write guard: a program in dev can't open the live database, and the other way round.
    file = paths.writable(paths.database_file)
    if not file.parent.is_dir():
        raise DatabaseError(f"The folder {file.parent} doesn't exist. Run `swish doctor` to create it.")
    try:
        with take_turn(paths.database_lock_file, timeout) as turn, _opened(paths, file, turn) as connection:
            yield connection
    except DatabaseBusyError as error:
        visit_log.record(paths, error.waited, 0.0, error.holder)
        raise


def record_turn(paths: Paths, turn: Turn, held: float, *, opening: float = 0.0, closing: float = 0.0) -> None:
    """Write down a turn that waited long, or that then kept the others waiting."""
    if held > SLOW_VISIT_SECONDS or turn.waited >= RECORD_WAIT_SECONDS:
        visit_log.record(paths, turn.waited, held, turn.waited_for, opening=opening, closing=closing)


@contextmanager
def _opened(paths: Paths, file: Path, turn: Turn) -> Iterator[duckdb.DuckDBPyConnection]:
    """The file opened for the one whose turn it is, and closed at the end of the block."""
    if turn.waited > LONG_WAIT_SECONDS:
        _log.warning(
            "Waited %.1f seconds for the database at %s, held by %s.",
            turn.waited,
            file,
            turn.waited_for or "a program that didn't say",
        )
    opened = time.monotonic()
    try:
        connection = duckdb.connect(str(file), config=config())
    except duckdb.Error as error:
        record_turn(paths, turn, time.monotonic() - opened)
        if not isinstance(error, duckdb.IOException):
            raise
        raise DatabaseError(
            f"The database at {file} can't be opened. Another program may have it open without going "
            "through swish, such as the DuckDB shell or a database viewer. Close it and try again. "
            f"To look at the database, use `swish db view`, which opens a copy. {error}"
        ) from error
    opening = time.monotonic() - opened
    failed = False
    try:
        connection.execute(queries.SET_UTC)
        yield connection
    except BaseException:
        failed = True
        raise
    finally:
        done = time.monotonic()
        try:
            connection.close()
        except duckdb.Error:
            # What went wrong in the visit says more than that closing the file then failed as well.
            if not failed:
                raise
            _log.exception("The database at %s could not be closed after an error.", file)
        finally:
            closed = time.monotonic()
            held = closed - opened
            if held > SLOW_VISIT_SECONDS:
                _log.warning("A visit to the database at %s took %.1f seconds.", file, held)
            record_turn(paths, turn, held, opening=opening, closing=closed - done)


@contextmanager
def transaction(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run the block as one transaction: all of it is kept, or on an error none of it."""
    connection.begin()
    try:
        yield
    except BaseException:
        try:
            connection.rollback()
        except duckdb.Error:
            # DuckDB has already given the transaction up. The error to raise is the one that caused it.
            _log.debug("The transaction could not be rolled back.", exc_info=True)
        raise
    connection.commit()
