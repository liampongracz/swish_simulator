"""The one door to the database. Every program reads and writes through ``visit``."""

from collections.abc import Iterator
from contextlib import contextmanager

import duckdb

from swish.common import Paths
from swish.db.connection import connect
from swish.db.migrations import check_current


@contextmanager
def visit(paths: Paths, timeout: float | None = None) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open this environment's database for one small piece of work, then close it.

    A second program waits its turn and never fails to open. The visit is refused if the database
    hasn't had exactly this checkout's migrations applied, so code never runs against a schema it
    wasn't written for. Keep a visit short: one game's load, or one run's rows.

    A job waits its turn for as long as it takes. A page someone is looking at gives ``timeout``, the
    seconds it can wait, and gets DatabaseBusyError if its turn hasn't come by then.
    """
    with connect(paths, timeout) as connection:
        check_current(connection, paths)
        yield connection
