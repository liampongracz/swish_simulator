"""The daily update: step 4 of the morning chain, after last night's games are loaded.

The design's step reads "player rates and the other daily features, then a fresh working copy of the
database". Here a feature isn't a table that is brought up to date: it is worked out when a game's
context is built, from what was known at the cutoff. So the update is what makes the day's builds
quick and the same as a backtest's:

1. It builds the context of each of the day's games that hasn't tipped, as known now, through one
   reader, the way a backtest builds a date. Every fit those builds ask for is worked out afresh
   from the games of before the week's Monday, and kept on disk (``swish.features.kept``).
2. The runs of the day then read those fits back, and work out only what changes during the day: who
   is listed, who is confirmed, what was entered by hand.

There is no separate Monday refit. A fit is as of the latest Monday whenever it is made, so the first
update of a week is the refit, and each later morning's makes the same fits again, which is how a
game loaded late or a corrected box score reaches them.

What was chosen is in docs/decisions/2026-12-08-the-daily-update.md.
"""

import time
from dataclasses import dataclass
from datetime import date, datetime

import duckdb

from swish.common import Paths
from swish.features import cache, queries
from swish.features.builder import context_from
from swish.features.context import Context
from swish.features.errors import FeatureError
from swish.features.kept import KeptFits
from swish.features.known import Known, refit_day
from swish.features.registry import Registry


@dataclass(frozen=True)
class Updated:
    """What one update did: the contexts it built, the games it couldn't build with the reason for
    each, the fits it worked out and kept, the earlier weeks whose fits it deleted, and how long the
    building took."""

    day: date
    cutoff: datetime
    monday: date
    built: tuple[Context, ...]
    held: tuple[tuple[str, str], ...]
    fits: int
    weeks_forgotten: int
    seconds: float


def update(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    registry: Registry,
    day: date,
    now: datetime,
    *,
    stage: int = 1,
) -> Updated:
    """Build the context of each game of ``day`` that hasn't tipped at ``now``, keep the week's fits
    and save the contexts.

    A game whose features can't be built is held alone, with the reason, and the others are built.
    A day with no game still to tip builds nothing: its fits are made by the next game day's update.
    """
    kept = KeptFits(paths, registry.feature_set_id, afresh=True)
    built: list[Context] = []
    held: list[tuple[str, str]] = []
    began = time.monotonic()
    with Known(db, now, kept) as known:
        cutoff = known.cutoff
        for (game_id,) in known.rows(queries.GAMES_STILL_TO_TIP, [day, cutoff]):
            try:
                built.append(context_from(known, registry, game_id, stage=stage))
            except FeatureError as error:
                held.append((game_id, str(error)))
    for context in built:
        cache.write(paths, context)
    monday = refit_day(cutoff)
    forgotten = kept.forget_before(monday)
    return Updated(
        day, cutoff, monday, tuple(built), tuple(held), len(kept.written), forgotten, time.monotonic() - began
    )
