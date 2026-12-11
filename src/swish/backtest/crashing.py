"""Scoring crashing the glass: the first part of step 2.3b of the possession model, on games held
out.

The design is in the Features tab, under "E. Team tendencies": E3 is a team's offensive rebound
rate beyond what its players' rebounding explains, and the rate its defense allows beyond its
players. Each game's context is built from what was known at the run's cutoff, and the game's own
rebounded misses are then read and set against it twice: with the ten players' rebounding shares
alone (C10, D6), and with the two teams' own tendencies added to them. The first is the reference
the teams' numbers have to beat.

What is scored is whether each rebounded miss went to the offense, to a player or to the team, by
log loss. A miss with other than five listed on a side is left out, with heaves and garbage time,
as the rebounding shares leave them out. The shares beside the shooter and E3 are all that is
built.
"""

from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.draws import SHARE_FEATURES, Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.tendencies import Against, _loss, band_of
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Registry, context_from
from swish.features.arithmetic import GARBAGE_TIME_MARGIN, GARBAGE_TIME_SECONDS_LEFT, REGULATION_SECONDS
from swish.features.known import Known
from swish.models import shares
from swish.models.crashing import Crashing, crashing, more_offensive, to_the_offense
from swish.models.shares import OFFENSIVE, Shares

CRASHING = "crashing the glass"
FEATURES = (*SHARE_FEATURES, "E3")
STAGE = 2
# How far from what the players' shares give the two teams were expected to move the offense's
# share of the rebounds, in the bands what was expected is shown by.
BANDS = (-0.03, -0.01, 0.01, 0.03)
_READ_AT = time(12)


def crashing_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the shares beside the shooter and crashing the glass built."""
    return registry_of(features, keep)


@dataclass
class Crashed:
    """What a walk of crashing the glass gives.

    ``draw`` has the score: the teams' tendencies added to the players' shares under ``players``,
    and the players' shares alone under ``league``. ``by`` has what was expected under each and
    what happened, by the band of ``BANDS`` the two teams were expected to move the offense's
    share by: ``teams`` with them in and ``league`` without, a row a rebounded miss.

    ``games`` counts the games walked, ``without_numbers`` those whose context had no league share
    or no number of E3 to start from, and ``without_rebounds`` those with no rebounded miss
    loaded.
    """

    run: str
    draw: Draw = field(default_factory=Draw)
    by: defaultdict[int, Against] = field(default_factory=lambda: defaultdict(Against))
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_rebounds: int = 0


def score_fives(
    crashed: Crashed,
    day: date,
    given: Shares,
    teams: Crashing,
    offense_team_id: int,
    defense_team_id: int,
    offense: Sequence[int],
    defense: Sequence[int],
    rebounded: int,
    got: int,
) -> None:
    """Score the rebounded misses of one five against another in one game: ``got`` of ``rebounded``
    went to the offense."""
    chances = shares.rebound(given, offense, defense)
    alone = sum(chance for (side, _), chance in chances.items() if side == OFFENSIVE)
    moved = to_the_offense(alone, more_offensive(teams, offense_team_id, defense_team_id))
    crashed.draw.add_losses(day, _loss(moved, got, rebounded), _loss(alone, got, rebounded), rebounded)
    crashed.by[band_of(moved - alone, BANDS)].add(moved * rebounded, alone * rebounded, got, rebounded)


def walk_crashing_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Crashed]:
    """Score crashing the glass on the finished games from ``first`` to ``last``, date by date,
    each game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``crashing_registry``, or any that builds the features scored. The registries share one
    reader. A date's rebounds are read only once its contexts are built, through the feature
    builder's reader opened the day after.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in db.execute(
        queries.GAMES_TO_WALK, [first, last, list(season_types)]
    ).fetchall():
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )
        if tip_at is not None:
            by_date[game_date][cutoff_of(run, game_date, tip_at)].append(game_id)

    every = [Crashed(run) for _ in registries]
    fits: dict[Hashable, Any] = {}
    garbage_time = (GARBAGE_TIME_MARGIN, REGULATION_SECONDS - GARBAGE_TIME_SECONDS_LEFT)
    for game_date in sorted(by_date):
        numbers: list[dict[str, tuple[Shares, Crashing] | None]] = [{} for _ in registries]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(numbers, registries, strict=True):
                        context = context_from(known, registry, game_id, stage=STAGE)
                        given, teams = shares.shares(context), crashing(context)
                        under[game_id] = None if given is None or teams is None else (given, teams)
        # Only now is the date's truth read.
        games = sorted(game_id for game_ids in by_date[game_date].values() for game_id in game_ids)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            played = known.rows(queries.REBOUNDS_PLAYED, [games, *garbage_time])
        seen = {game_id for game_id, *_ in played}
        for crashed, under in zip(every, numbers, strict=True):
            for game_id, offense_team, defense_team, offense, defense, rebounded, got in played:
                read = under[game_id]
                if read is not None:
                    score_fives(
                        crashed, game_date, *read, int(offense_team), int(defense_team),
                        [int(player) for player in offense], [int(player) for player in defense],
                        int(rebounded), int(got),
                    )  # fmt: skip
            crashed.games += len(games)
            crashed.dates += 1
            crashed.without_numbers += sum(read is None for read in under.values())
            crashed.without_rebounds += len(set(games) - seen)
    return every


def walk_crashing(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Crashed:
    """Score crashing the glass under one registry, as ``walk_crashing_each`` does under each of
    several."""
    [crashed] = walk_crashing_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return crashed
