"""The one reader: what the database held that was known at a cutoff.

Every feature reads history through a ``Known``, and so through the views in ``queries.KNOWN_VIEWS``.
The rule of the cutoff is applied there and nowhere else:

- **A row with a time of its own** (an injury report, a posted lineup) is known from that time. One
  timed exactly at the cutoff is used, and one a second later is not.
- **A game's result**, with its box scores and everything else the game produced, is known from 6:00
  AM Eastern on the day after the game's date. Games are used by their date, as the design says, and
  6:00 AM is the hour of the morning's collection, when the files of last night's games are fetched.
- **The schedule** is known ahead: every game's date, tip time, teams and arena. Whether a game was
  postponed is known once its day has passed. A team's rest and travel are worked out in the view
  from the games before that weren't known to be postponed, and never read from the columns the
  schedule parser stores, which leave out every game postponed since.

Nothing here reads the market schema. ``tests/test_market_wall.py`` holds that.
"""

import re
from collections.abc import Callable, Hashable, MutableMapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from types import TracebackType
from typing import Any, Self

import duckdb

from swish.common import EASTERN
from swish.features import queries
from swish.features.context import Game
from swish.features.errors import FeatureError

# The Eastern hour from which the games of the day before count as known.
RESULTS_KNOWN_AT = time(6)

VIEWS: frozenset[str] = frozenset(view.name for view in queries.KNOWN_VIEWS)

_KNOWN_NAME = re.compile(r"\bknown_[a-z0-9_]+\b")
# The one name that starts like a view and is a column: when a row was known.
_COLUMNS = frozenset({"known_at"})
# A table or a view written with its schema, as every migration and every queries.py writes them.
_SCHEMA_NAME = re.compile(r"\b(ops|ref|core|pregame|market|model|output|api)\s*\.\s*\w+", re.IGNORECASE)


def results_through(cutoff: datetime) -> date:
    """The last Eastern date whose games' results were known at the cutoff."""
    eastern = cutoff.astimezone(EASTERN)
    days_back = 1 if eastern.time() >= RESULTS_KNOWN_AT else 2
    return eastern.date() - timedelta(days=days_back)


def refit_day(cutoff: datetime) -> date:
    """The Monday a fitted feature is as of at a cutoff: the latest one on or before the cutoff's
    Eastern date. The fit uses games before it."""
    day = cutoff.astimezone(EASTERN).date()
    return day - timedelta(days=day.weekday())


def views_named(sql: str) -> set[str]:
    """The reader's views a statement names.

    Raises FeatureError if it names anything else that could hold history: a table or a view with its
    schema, or a known_ name the reader doesn't have.
    """
    sql = sql.replace('"', "")
    reached = _SCHEMA_NAME.search(sql)
    if reached is not None:
        raise FeatureError(
            f"A feature's statement names {reached.group(0)}. A feature reads history only through "
            f"the reader's views, which hold what was known at the cutoff: {', '.join(sorted(VIEWS))}."
        )
    named = set(_KNOWN_NAME.findall(sql)) - _COLUMNS
    unknown = sorted(named - VIEWS)
    if unknown:
        raise FeatureError(
            f"A feature's statement names {', '.join(unknown)}, which the reader doesn't have. "
            f"Its views are: {', '.join(sorted(VIEWS))}."
        )
    return named


class Known:
    """The database as it was known at one cutoff. Open it with ``with``, on a connection from
    ``swish.db.visit`` or ``swish.db.read_copy``.

    One reader is open on a connection at a time, because the cutoff is the connection's. ``read``
    collects the views read through it, so the builder can check them against what a feature declares.

    A reader is often asked for several games of one night, and a fit over the league's games is the
    same for each of them. ``once`` remembers such work for as long as the reader is open. Nothing is
    remembered from one reader to the next, unless the caller hands every reader the same ``fits``: a
    place to keep what ``weekly`` works out. A fit of one Monday is then worked out once for all the
    readers of its week. The caller vouches that the games of before the Monday are the same for
    all of them. A backtest reading a copy can, and hands in a dictionary. A live build hands in
    the fits the daily update kept that morning (``swish.features.kept``). The leak check and a
    build by hand hand in nothing.

    ``drafts`` are the draft overrides of a what-if run, by ID, which are read beside the saved ones. No
    other reader sees a draft.
    """

    def __init__(
        self,
        db: duckdb.DuckDBPyConnection,
        cutoff: datetime,
        fits: MutableMapping[Hashable, Any] | None = None,
        drafts: Sequence[int] = (),
    ) -> None:
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise FeatureError(
                f"The cutoff {cutoff.isoformat()} has no time zone. A cutoff is one moment, so it carries "
                "its zone."
            )
        self.cutoff = cutoff.astimezone(UTC)
        self.read: set[str] = set()
        self._db = db
        self._open = False
        self._worked_out: dict[Hashable, Any] = {}
        self._fits = fits
        self._drafts = list(drafts)

    def __enter__(self) -> Self:
        if self._db.execute(queries.OPEN_CUTOFF).fetchall()[0][0] is not None:
            raise FeatureError(
                "A reader is already open on this connection. Close it before opening one for another "
                "cutoff, or the first would read at the second's cutoff."
            )
        self._db.execute(queries.SET_CUTOFF, [self.cutoff])
        self._db.execute(queries.SET_RESULTS_THROUGH, [results_through(self.cutoff)])
        for view in queries.KNOWN_VIEWS:
            self._db.execute(view.sql)
        if self._drafts:
            self._db.execute(queries.SET_DRAFTS, [self._drafts])
            self._db.execute(queries.DRAFTED_OVERRIDES)
        self._open = True
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._open = False
        self._worked_out.clear()
        # With the cutoff gone, a view left behind on the connection gives no rows.
        self._db.execute(queries.CLEAR_CUTOFF)
        self._db.execute(queries.CLEAR_RESULTS_THROUGH)
        self._db.execute(queries.CLEAR_DRAFTS)

    def rows(self, sql: str, parameters: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """Run one statement of ``swish.features.queries`` and return its rows.

        The statement may name the reader's views and nothing else of the database.
        """
        if not self._open:
            raise FeatureError("This reader is closed. A feature reads only while its build is under way.")
        named = views_named(sql)
        self.read |= named
        return self._db.execute(sql, list(parameters)).fetchall()

    def once[Worked](self, key: Hashable, work: Callable[[], Worked]) -> Worked:
        """What ``work`` gives, worked out the first time it is asked for under ``key`` and remembered
        until the reader closes.

        It is for work that is the same for every game read through one reader, such as a fit over the
        league's games. The key names everything the work depends on besides the reader: the feature,
        the season and the feature's settings. The database doesn't change under an open reader, so
        what was worked out once through it is still right.
        """
        if not self._open:
            raise FeatureError("This reader is closed. A feature reads only while its build is under way.")
        return self._remembered(self._worked_out, key, work)

    def weekly[Worked](self, key: Hashable, work: Callable[[], Worked]) -> Worked:
        """What ``work`` gives, for work that reads only games of before the refit day: a fit as of
        the latest Monday.

        It is remembered like ``once``. If the reader was handed a place to keep fits, it is kept
        there too, under the refit day and the last day whose results the fit could use, and the next
        reader of the same week takes it from there.
        """
        fits = self._fits
        if fits is None:
            return self.once(key, work)
        monday = refit_day(self.cutoff)
        through = min(results_through(self.cutoff), monday - timedelta(days=1))
        return self.once(key, lambda: self._remembered(fits, (monday, through, key), work))

    def _remembered[Worked](
        self, kept: MutableMapping[Hashable, Any], key: Hashable, work: Callable[[], Worked]
    ) -> Worked:
        if key not in kept:
            # The views the work reads are kept with it, so a feature that is answered from memory
            # is still held to the sources it declares.
            before, self.read = self.read, set()
            try:
                kept[key] = (work(), frozenset(self.read))
            finally:
                self.read |= before
        worked: Worked
        worked, views = kept[key]
        self.read |= views
        return worked

    def game(self, game_id: str) -> Game:
        """One game as the schedule has it. Raises FeatureError if the schedule has no such game."""
        found = self.rows(queries.GAME, [game_id])
        if not found:
            raise FeatureError(
                f"The schedule has no game {game_id}. Run `swish parse schedule` if it is new."
            )
        return Game(*found[0])
