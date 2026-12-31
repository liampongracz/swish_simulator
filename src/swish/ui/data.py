"""How the pages reach the database, and how long an answer is kept.

Today's pages make one short visit to the live database and keep the answer for 30 seconds, so a page
costs at most two visits a minute however often it is refreshed. A page waits at most 5 seconds for its
turn. When the database is busy for longer it shows the last answer it had, and says from when. History
pages read the working copy, which never keeps a writer waiting, and keep an answer until the copy is
made again.

What is kept is shared by every open tab, since one person uses the app.
"""

import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import streamlit as st

from swish.common import Environment, Paths, Runtime, SystemClock, read_checkout, resolve_paths, start
from swish.db import (
    DatabaseBusyError,
    DatabaseError,
    Version,
    copy_being_read,
    newest_copy,
    read_copy,
    visit,
)

# How long an answer from the live database is kept, in seconds.
LIVE_SECONDS = 30
# How long a page waits for its turn at the database, in seconds.
WAIT_SECONDS = 5.0
# How many answers are kept: those to fall back on when the database is busy, and those of history.
KEPT_ANSWERS = 100
# How often a live app looks whether the live copy has moved from under it, in seconds.
_LOOK_SECONDS = 60


@dataclass(frozen=True)
class Answer[T]:
    """What a query gave, and when it was asked."""

    value: T
    read_at: datetime
    # True when the database was busy and this is the last answer from before.
    busy: bool = False


class LastAnswers:
    """The last answer to each question, to fall back on. The oldest is dropped when there are many."""

    def __init__(self, most: int = KEPT_ANSWERS) -> None:
        self._most = most
        self._found: OrderedDict[tuple[Any, ...], Answer[Any]] = OrderedDict()
        self._lock = threading.Lock()

    def keep(self, key: tuple[Any, ...], answer: Answer[Any]) -> None:
        with self._lock:
            self._found[key] = answer
            self._found.move_to_end(key)
            while len(self._found) > self._most:
                self._found.popitem(last=False)

    def get(self, key: tuple[Any, ...]) -> Answer[Any] | None:
        with self._lock:
            return self._found.get(key)


def now() -> datetime:
    """The time now. The one place the pages take it from, so a test can set it."""
    return SystemClock().now()


def next_minute() -> datetime:
    """The next whole minute, for a query that is asked how things stand now. Its answer can be kept, where
    one asked for by the second never could, and it has what was saved a moment ago."""
    return now().replace(second=0, microsecond=0) + timedelta(minutes=1)


@st.cache_resource(show_spinner=False)
def _started(home: str, checkout: str, environment: str) -> Runtime:
    return start(announces=False)


def runtime() -> Runtime:
    """The paths and settings the app runs with, read once. Raises StartupError where a program may not
    start, and looks again the next time."""
    paths = resolve_paths()
    return _started(str(paths.home), str(paths.checkout), paths.environment.value)


@st.cache_data(ttl=_LOOK_SECONDS, show_spinner=False)
def _commit(checkout: str, _paths: Paths) -> str | None:
    return read_checkout(_paths).commit


def moved(runtime: Runtime) -> bool:
    """Whether a deploy has moved the live copy since the app was started. The app still has the old
    code in memory, and the database may have changed under it."""
    if runtime.environment is not Environment.LIVE:
        return False
    return _commit(str(runtime.paths.checkout), runtime.paths) != runtime.checkout.commit


@st.cache_resource(show_spinner=False)
def _last_answers() -> LastAnswers:
    return LastAnswers()


def _name(ask: Callable[..., Any]) -> str:
    return f"{ask.__module__}.{ask.__qualname__}"


@st.cache_data(ttl=LIVE_SECONDS, max_entries=KEPT_ANSWERS, show_spinner=False)
def _visited(name: str, database: str, args: tuple[Any, ...], _paths: Paths, _ask: Any) -> Answer[Any]:
    with visit(_paths, timeout=WAIT_SECONDS) as db:
        return Answer(_ask(db, *args), now())


def live_query[T](paths: Paths, ask: Callable[..., T], *args: Any) -> Answer[T]:
    """Ask the live database, or give the answer of the last 30 seconds. ``ask`` is a function of
    ``swish.ui.queries``, called with the open connection and ``args``.

    When another program keeps the database for 5 seconds, this is the last answer there was, marked
    ``busy``. Raises DatabaseBusyError when there was none, and DatabaseError when there is no database
    or it isn't at this checkout's migrations.
    """
    if not paths.database_file.is_file():
        # Opening it would make an empty one.
        raise DatabaseError(
            f"There is no {paths.environment.value} database at {paths.database_file} yet. "
            "Run `swish db migrate` to make it."
        )
    key = (_name(ask), str(paths.database_file), args)
    kept = _last_answers()
    try:
        answer: Answer[T] = _visited(*key, paths, ask)
    except DatabaseBusyError:
        last = kept.get(key)
        if last is None:
            raise
        return replace(last, busy=True)
    kept.keep(key, answer)
    return answer


def look[T](paths: Paths, ask: Callable[..., T], *args: Any) -> T:
    """Ask the live database how things stand this moment, for a page that waits for something. Nothing is
    kept. Raises DatabaseBusyError when another program keeps the database for 5 seconds."""
    with visit(paths, timeout=WAIT_SECONDS) as db:
        return ask(db, *args)


def forget() -> None:
    """Drop the answers of the live database that are kept, so that the pages read it again."""
    _visited.clear()


def change[T](paths: Paths, write: Callable[..., T], *args: Any, **how: Any) -> T:
    """Make one change to the live database in a short visit of its own, and give what ``write`` gives. It
    is a function of ``swish.overrides`` or ``swish.db.run_queue``: the pages change nothing else.

    The answers kept are dropped, so the page shows the change at once. Raises DatabaseBusyError when
    another program keeps the database for 5 seconds, and nothing is changed then.
    """
    with visit(paths, timeout=WAIT_SECONDS) as db:
        done = write(db, *args, **how)
    _visited.clear()
    return done


class _AnotherCopyError(Exception):
    """An answer that isn't from the copy it was asked of. Raised, because what is raised isn't kept."""

    def __init__(self, answer: Answer[Any]) -> None:
        super().__init__()
        self.answer = answer


@st.cache_data(max_entries=KEPT_ANSWERS, show_spinner=False)
def _copied(
    name: str, copy: str, version: Version, args: tuple[Any, ...], _paths: Paths, _ask: Any
) -> Answer[Any]:
    with read_copy(_paths) as db:
        given = copy_being_read(_paths) or version
        answer = Answer(_ask(db, *args), datetime.fromtimestamp(given[0] / 1e9, UTC))
    if given != version:
        raise _AnotherCopyError(answer)
    return answer


def history_query[T](paths: Paths, ask: Callable[..., T], *args: Any) -> Answer[T]:
    """Ask the working copy, or give the answer kept since it was last made. ``read_at`` is when the
    copy was made. Where there is no copy yet, it asks the live database as ``live_query`` does.

    While another page still reads an older copy, DuckDB gives this one that copy too. Its answer is
    shown with the time that copy was made, and isn't kept as the new copy's.
    """
    version = newest_copy(paths)
    if version is None:
        return live_query(paths, ask, *args)
    answer: Answer[T]
    try:
        answer = _copied(_name(ask), str(paths.database_working_file), version, args, paths, ask)
    except _AnotherCopyError as other:
        answer = other.answer
    return answer
