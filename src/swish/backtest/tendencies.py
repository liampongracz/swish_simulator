"""Scoring a team's tendencies: step 2.3a of the possession model, on games held out.

The design is in the Possession model tab, under "Build steps and tests": step 2.3 is judged by
possessions per game, which wait for simulated games. This scores what they start from. Each
game's context is built from what was known at the run's cutoff, and the game's own first chances
are then read and set against it twice: with each team given its own numbers, and with every team
given the league's. The second is the reference a team's own numbers have to beat.

- ``LENGTH``: how many seconds each team's possessions took to the end of their first chance, on
  average over the game, against pace (E1) for its offense and its opponent's defense. One row
  for each team in each game, by absolute error in seconds.
- ``TRANSITION``: whether each possession a team began with the ball won in play was in
  transition, against transition frequency (E2). One row for each such possession, by log loss.

A chance the horn cut or that ended in a heave is left out, as the features leave it out. Only the
two features are built, so a season takes a minute or two.
"""

import math
from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.draws import Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Registry, context_from
from swish.features.known import Known
from swish.models.tempo import Tempo, first_chance_seconds, of_the_league, runs, tempo

LENGTH, TRANSITION = "chance length", "transition"
SCORED = (LENGTH, TRANSITION)
# The features each is scored from. No other is built.
READ_BY = {LENGTH: ("E1",), TRANSITION: ("E2",)}
FEATURES = ("E1", "E2")
STAGE = 2
# How far from the league's a team was expected to be, in the bands what was expected is shown by:
# seconds to the end of a first chance, and the share of possessions won in play in transition.
LENGTH_BANDS = (-0.4, -0.15, 0.15, 0.4)
TRANSITION_BANDS = (-0.03, -0.01, 0.01, 0.03)
_READ_AT = time(12)


def tendencies_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the tendencies built, or only some of them."""
    return registry_of(features, keep)


def band_of(apart: float, bands: Sequence[float]) -> int:
    """The place of the band a difference from the league's falls in: 0 for under the first edge,
    and one more for each edge it is at or past."""
    return sum(apart >= edge for edge in bands)


@dataclass
class Against:
    """What was expected under each version and what happened, added up over some rows."""

    rows: int = 0
    teams: float = 0.0
    league: float = 0.0
    happened: float = 0.0

    def add(self, teams: float, league: float, happened: float, rows: int = 1) -> None:
        self.rows += rows
        self.teams += teams
        self.league += league
        self.happened += happened


@dataclass
class Tended:
    """What a walk of the tendencies gives.

    ``draws`` has each score, the teams' own numbers under ``players`` as a draw's are. ``by`` has,
    for each, what was expected and what happened by the band the teams' expected difference from
    the league's fell in: for ``LENGTH`` the seconds, a row a team in a game, and for
    ``TRANSITION`` the possessions in transition, a row a possession won in play.

    ``games`` counts the games walked, ``without_numbers`` those whose context had no league number
    to start from, and ``without_chances`` those with no chance loaded.
    """

    run: str
    draws: dict[str, Draw] = field(default_factory=lambda: {name: Draw() for name in SCORED})
    by: dict[str, defaultdict[int, Against]] = field(
        default_factory=lambda: {name: defaultdict(Against) for name in SCORED}
    )
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_chances: int = 0


def _loss(chance: float, happened: int, rows: int) -> float:
    """The log loss, added up, of ``rows`` things each given one chance, of which ``happened`` did."""
    held = min(max(chance, PROBABILITY_FLOOR), 1.0 - PROBABILITY_FLOOR)
    return -(happened * math.log(held) + (rows - happened) * math.log(1.0 - held))


def score_team(
    tended: Tended,
    day: date,
    given: Tempo,
    offense_team_id: int,
    defense_team_id: int,
    chances: int,
    seconds: float,
    won_in_play: int,
    in_transition: int,
) -> None:
    """Score one team's first chances in one game, under the teams' numbers and under the league's."""
    league = of_the_league(given)
    if chances:
        expected = first_chance_seconds(given, offense_team_id, defense_team_id)
        usual = first_chance_seconds(league, offense_team_id, defense_team_id)
        took = seconds / chances
        tended.draws[LENGTH].add_losses(day, abs(expected - took), abs(usual - took))
        tended.by[LENGTH][band_of(expected - usual, LENGTH_BANDS)].add(expected, usual, took)
    if won_in_play:
        share = runs(given, offense_team_id, defense_team_id)
        usual = runs(league, offense_team_id, defense_team_id)
        tended.draws[TRANSITION].add_losses(
            day,
            _loss(share, in_transition, won_in_play),
            _loss(usual, in_transition, won_in_play),
            won_in_play,
        )
        tended.by[TRANSITION][band_of(share - usual, TRANSITION_BANDS)].add(
            share * won_in_play, usual * won_in_play, in_transition, won_in_play
        )


def walk_tendencies_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Tended]:
    """Score the tendencies on the finished games from ``first`` to ``last``, date by date, each
    game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``tendencies_registry``, or any that builds the features scored. The registries share one
    reader. A date's chances are read only once its contexts are built, through the feature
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

    every = [Tended(run) for _ in registries]
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        numbers: list[dict[str, Tempo | None]] = [{} for _ in registries]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(numbers, registries, strict=True):
                        under[game_id] = tempo(context_from(known, registry, game_id, stage=STAGE))
        # Only now is the date's truth read.
        games = sorted(game_id for game_ids in by_date[game_date].values() for game_id in game_ids)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            played = known.rows(queries.FIRST_CHANCES_PLAYED, [games])
        seen = {game_id for game_id, *_ in played}
        for tended, under in zip(every, numbers, strict=True):
            for game_id, offense, defense, chances, seconds, won, ran in played:
                given = under[game_id]
                if given is not None:
                    score_team(
                        tended, game_date, given, offense, defense, int(chances), float(seconds or 0),
                        int(won), int(ran),
                    )  # fmt: skip
            tended.games += len(games)
            tended.dates += 1
            tended.without_numbers += sum(given is None for given in under.values())
            tended.without_chances += len(set(games) - seen)
    return every


def walk_tendencies(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Tended:
    """Score the tendencies under one registry, as ``walk_tendencies_each`` does under each of
    several."""
    [tended] = walk_tendencies_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return tended
