"""Scoring the draws of a chance: steps 2.2a and 2.2b of the possession model, on chances held out.

The design is in the Possession model tab, under "Build steps and tests", and in the Backtest and
scoring tab: a draw is scored by log loss, the penalty for the chance given to what happened. Each
game's context is built from what was known at the run's cutoff, and the game's own chances are
then read and each draw of each chance is scored twice: with every player given the league's rates,
and with each player given his own. The first is the reference a model has to beat.

**The draws**, each over the chances it has something to say of:

1. ``WHO``: which of the five on offense ended the chance, or the team, over the chances ended by
   a field goal attempt, a trip to the line from a shooting foul or a turnover.
2. ``TURNOVER``: whether a chance a player ended was a turnover with a steal, one without, or
   neither.
3. ``ZONE``: which zone a field goal attempt came from.
4. ``FOUL``: whether a try, a field goal attempt or a fouled miss, drew a shooting foul. It is
   scored by what the shot was worth and not by its zone, as a fouled miss has a zone in some
   seasons only.
5. ``MAKE``: whether an attempt that drew no foul went in.
6. ``THROUGH``: whether a try that drew a shooting foul went in. A fouled three goes in at the
   league's rate for every player, so only the twos can tell the two versions apart.
7. ``FREE_THROW``: whether each free throw of those chances went in.

The five on the floor are the five who were: this scores the rates with the rotation known, which
is the design's "actual rotation" run. Heaves and garbage time are left out, as the rates leave
them out.

Only the features the draws read are built, so a season takes minutes and not the hour a whole
context would.
"""

import math
from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR, Compared, compare_sums
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Registry, context_from, read_registry
from swish.features.arithmetic import GARBAGE_TIME_MARGIN, GARBAGE_TIME_SECONDS_LEFT, REGULATION_SECONDS
from swish.features.known import Known
from swish.models.draws import (
    VALUES,
    ZONES,
    Offense,
    fouled_on,
    free_throw,
    makes,
    makes_through,
    of_the_league,
    offense,
    turnover,
    who_ends,
    zones,
)

WHO, TURNOVER, ZONE, MAKE = "who ends it", "turnover", "shot zone", "make or miss"
FOUL, THROUGH, FREE_THROW = "shooting foul", "through a foul", "free throw"
DRAWS = (WHO, TURNOVER, ZONE, FOUL, MAKE, THROUGH, FREE_THROW)
# The features the draws read. No other is built.
FEATURES = ("C1", "C2", "C3", "C5", "C7", "C8")
# What a try was worth, in words, for the draws shown by it, and the one line of free throws.
WORTH = {2: "twos", 3: "threes"}
EVERY = "every one"
# The stage those features enter at.
STAGE = 2
# What a chance a player ended was, for the turnover draw.
WITH_A_STEAL, WITHOUT_ONE, NEITHER = "with a steal", "without one", "no turnover"
# The bands a player's chance of ending a chance is shown by: each from its number up to the next.
WHO_BANDS = (0.0, 0.10, 0.15, 0.20, 0.25, 0.30)
# A game's chances are read through the feature builder's reader, opened at this time on the day
# after, when the game's result is known.
_READ_AT = time(12)


def only(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> FeaturesSettings:
    """The registry's settings with only some features built: every other is marked dropped, which
    is how a registry says a feature isn't built.

    Raises BacktestError for a feature the registry doesn't have.
    """
    unknown = sorted(set(keep) - set(features.features))
    if unknown:
        raise BacktestError(f"The registry has no {', '.join(unknown)} to score the draws with.")
    kept = {
        feature_id: entry if feature_id in keep else entry.model_copy(update={"status": "dropped"})
        for feature_id, entry in features.features.items()
    }
    return features.model_copy(update={"features": kept})


def registry_of(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only some features built, as ``only`` has it. The feature set it names is
    its own, and nothing built under it is saved.

    Raises BacktestError for a feature the registry doesn't have.
    """
    return read_registry(only(features, keep))


def _loss(chance: float) -> float:
    """The penalty for the chance given to what happened: minus its natural log, with the chance
    held off 0 and 1 as ``swish.backtest.scoring`` holds it."""
    return -math.log(min(max(chance, PROBABILITY_FLOOR), 1.0 - PROBABILITY_FLOOR))


@dataclass
class Draw:
    """One draw scored on the same rows under the players' rates and under the league's: each
    date's sum of losses, and how many rows they are."""

    players: defaultdict[date, float] = field(default_factory=lambda: defaultdict(float))
    league: defaultdict[date, float] = field(default_factory=lambda: defaultdict(float))
    rows: defaultdict[date, int] = field(default_factory=lambda: defaultdict(int))

    def add(self, day: date, players: float, league: float) -> None:
        """One row: the chance each version gave to what happened."""
        self.players[day] += _loss(players)
        self.league[day] += _loss(league)
        self.rows[day] += 1

    def compared(self) -> Compared | None:
        """The players' rates against the league's, with the game dates resampled. None with no
        row."""
        return compare_sums(self.players, self.league, self.rows)


@dataclass
class Expected:
    """How often something was expected under each version and how often it happened, over some
    rows."""

    rows: int = 0
    players: float = 0.0
    league: float = 0.0
    happened: int = 0

    def add(self, players: float, league: float, happened: bool) -> None:
        self.rows += 1
        self.players += players
        self.league += league
        self.happened += happened


@dataclass
class Drawn:
    """What a walk of the draws gives.

    ``draws`` has each draw's scores. ``by`` has, for each draw, how often each thing was expected
    and how often it happened: for ``WHO`` by the band of the chance a player was given, for
    ``TURNOVER`` by its kind, for ``ZONE`` and ``MAKE`` by the zone, for ``FOUL`` and ``THROUGH``
    by what the try was worth, and for ``FREE_THROW`` in one line.

    ``games`` counts the games walked, ``without_rates`` those whose context had no league rate to
    draw from, and ``without_chances`` those with no chance loaded. ``unplaced`` counts the chances
    ended by a player who wasn't one of the five on the floor, as a free throw shooter sent on for
    the trip isn't, and ``short_handed`` those with other than five on the floor. Both are left
    out of ``WHO``.
    """

    run: str
    draws: dict[str, Draw] = field(default_factory=lambda: {draw: Draw() for draw in DRAWS})
    by: dict[str, defaultdict[str, Expected]] = field(
        default_factory=lambda: {draw: defaultdict(Expected) for draw in DRAWS}
    )
    games: int = 0
    dates: int = 0
    without_rates: int = 0
    without_chances: int = 0
    unplaced: int = 0
    short_handed: int = 0


def band_of(chance: float) -> str:
    """The band of ``WHO_BANDS`` a chance falls in, in words."""
    low = max(edge for edge in WHO_BANDS if edge <= chance)
    place = WHO_BANDS.index(low)
    if place == len(WHO_BANDS) - 1:
        return f"{low:.0%} or more"
    return f"{low:.0%} to {WHO_BANDS[place + 1]:.0%}"


def score_chance(
    drawn: Drawn,
    day: date,
    rates: Offense,
    five: Sequence[int],
    player_id: int | None,
    end_type: str,
    turnover_type: str | None,
    zone: str | None,
    is_made: bool | None,
    is_shooting_foul: bool,
    in_transition: bool,
    shot_value: int | None = None,
    fta: int = 0,
    ftm: int = 0,
) -> None:
    """Score each draw one chance has something to say of, under the players' rates and under the
    league's."""
    league = of_the_league(rates)
    if len(five) != len(set(five)) or len(five) != 5:
        drawn.short_handed += 1
    elif player_id is not None and player_id not in five:
        drawn.unplaced += 1
    else:
        mine, usual = who_ends(rates, five), who_ends(league, five)
        drawn.draws[WHO].add(day, mine[player_id], usual[player_id])
        for on_floor in five:
            drawn.by[WHO][band_of(mine[on_floor])].add(mine[on_floor], usual[on_floor], on_floor == player_id)
    if player_id is None:
        return

    def score(draw: str, shown: str, chance: float, chance_usual: float, happened: bool) -> None:
        """One draw of two outcomes: the chance each version gave to the one that happened."""
        drawn.draws[draw].add(
            day, chance if happened else 1 - chance, chance_usual if happened else 1 - chance_usual
        )
        drawn.by[draw][shown].add(chance, chance_usual, happened)

    lost = {WITH_A_STEAL: turnover(rates, player_id)[0], WITHOUT_ONE: turnover(rates, player_id)[1]}
    lost_usual = {WITH_A_STEAL: turnover(league, player_id)[0], WITHOUT_ONE: turnover(league, player_id)[1]}
    lost[NEITHER], lost_usual[NEITHER] = (
        1 - lost[WITH_A_STEAL] - lost[WITHOUT_ONE],
        1 - lost_usual[WITH_A_STEAL] - lost_usual[WITHOUT_ONE],
    )
    what = NEITHER if end_type != "turnover" else WITH_A_STEAL if turnover_type == "live" else WITHOUT_ONE
    drawn.draws[TURNOVER].add(day, lost[what], lost_usual[what])
    for kind in (WITH_A_STEAL, WITHOUT_ONE):
        drawn.by[TURNOVER][kind].add(lost[kind], lost_usual[kind], kind == what)
    if end_type == "turnover":
        return
    for went_in in [True] * ftm + [False] * (fta - ftm):
        score(FREE_THROW, EVERY, free_throw(rates, player_id), free_throw(league, player_id), went_in)
    is_shot = end_type in ("made_fg", "missed_fg")
    if shot_value in VALUES:
        worth = WORTH[shot_value]
        score(
            FOUL,
            worth,
            fouled_on(rates, player_id, shot_value),
            fouled_on(league, player_id, shot_value),
            is_shooting_foul,
        )
        if is_shooting_foul:
            through = makes_through(rates, player_id, shot_value)
            score(THROUGH, worth, through, makes_through(league, player_id, shot_value), is_shot)
    if not is_shot or zone not in ZONES:
        return
    mix = zones(rates, player_id, in_transition=in_transition)
    mix_usual = zones(league, player_id, in_transition=in_transition)
    place = ZONES.index(zone)
    drawn.draws[ZONE].add(day, mix[place], mix_usual[place])
    for at, other in enumerate(ZONES):
        drawn.by[ZONE][other].add(mix[at], mix_usual[at], other == zone)
    if not is_shooting_foul:
        score(MAKE, zone, makes(rates, player_id, zone), makes(league, player_id, zone), bool(is_made))


def walk_draws_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Drawn]:
    """Score the draws on every chance of the finished games from ``first`` to ``last``, date by
    date, each game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from ``registry_of``,
    or any that builds the features the draws read. The registries share one reader, so what
    doesn't depend on a feature's numbers is read once for all of them. A date's chances are read
    only once its contexts are built, through the feature builder's reader opened the day after.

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

    every = [Drawn(run) for _ in registries]
    fits: dict[Hashable, Any] = {}
    garbage_time = (GARBAGE_TIME_MARGIN, REGULATION_SECONDS - GARBAGE_TIME_SECONDS_LEFT)
    for game_date in sorted(by_date):
        rates: list[dict[str, Offense | None]] = [{} for _ in registries]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(rates, registries, strict=True):
                        under[game_id] = offense(context_from(known, registry, game_id, stage=STAGE))
        # Only now is the date's truth read.
        games = sorted(game_id for game_ids in by_date[game_date].values() for game_id in game_ids)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            played = known.rows(queries.CHANCES_PLAYED, [games, *garbage_time])
        seen = {game_id for game_id, *_ in played}
        for drawn, under in zip(every, rates, strict=True):
            for game_id, five, *chance in played:
                mine = under[game_id]
                if mine is not None:
                    score_chance(drawn, game_date, mine, five, *chance)
            drawn.games += len(games)
            drawn.dates += 1
            drawn.without_rates += sum(mine is None for mine in under.values())
            drawn.without_chances += len(set(games) - seen)
    return every


def walk_draws(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Drawn:
    """Score the draws under one registry, as ``walk_draws_each`` does under each of several."""
    [drawn] = walk_draws_each(db, first, last, run, [registry], season_types=season_types, holdout=holdout)
    return drawn
