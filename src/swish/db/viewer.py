"""A copy of the database for a person to look at, opened in DuckDB's browser UI.

DuckDB lets one program hold a database file, so a viewer left open on the real file would stop every
job. The viewer opens a copy instead. The copy is made while holding the lock file, so no program is
part way through a write, and it is removed when the viewer closes.
"""

import fcntl
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from swish.common import Paths
from swish.db import queries
from swish.db.connection import take_turn
from swish.db.errors import DatabaseError

# Where DuckDB's UI extension serves the viewer.
VIEWER_URL = "http://localhost:4213"


def _wal(file: Path) -> Path:
    """The file beside a database where DuckDB keeps changes it hasn't yet folded into it."""
    return file.with_name(f"{file.name}.wal")


def _remove(file: Path) -> None:
    file.unlink(missing_ok=True)
    _wal(file).unlink(missing_ok=True)


@contextmanager
def viewing_copy(paths: Paths) -> Iterator[Path]:
    """Copy this environment's database, keep the copy for the block and remove it afterwards.

    One copy exists at a time, so a second viewer is refused while the first is open.
    """
    source = paths.database_file
    target = paths.writable(paths.database_view_file)
    if not source.is_file():
        raise DatabaseError(
            f"There is no {paths.environment.value} database at {source} yet. Run `swish db migrate`."
        )
    with paths.writable(paths.database_view_lock_file).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DatabaseError(
                f"A viewer is already open on the {paths.environment.value} database. "
                "Close it before opening another."
            ) from None
        try:
            _remove(target)
            with take_turn(paths.database_lock_file):
                shutil.copyfile(source, target)
                # A program that stopped part way leaves its last changes here, so they come too.
                if _wal(source).is_file():
                    shutil.copyfile(_wal(source), _wal(target))
            yield target
        finally:
            _remove(target)
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def open_viewer(paths: Paths) -> Iterator[Path]:
    """Serve a copy of this environment's database at ``VIEWER_URL`` until the block ends."""
    with viewing_copy(paths) as file:
        connection = duckdb.connect(str(file))
        try:
            try:
                connection.execute(queries.INSTALL_UI)
                connection.execute(queries.LOAD_UI)
            except duckdb.Error as error:
                raise DatabaseError(
                    "The viewer needs DuckDB's ui extension, which DuckDB downloads once from "
                    f"extensions.duckdb.org. It couldn't be loaded. {error}"
                ) from error
            try:
                # Ask the viewer's own connections for UTC, which the logs and the database use.
                connection.execute(queries.SET_UTC_FOR_EVERY_CONNECTION)
                connection.execute(queries.START_UI)
            except duckdb.Error as error:
                raise DatabaseError(
                    f"The viewer couldn't start. Another program may be using {VIEWER_URL}. {error}"
                ) from error
            yield file
        finally:
            connection.close()
