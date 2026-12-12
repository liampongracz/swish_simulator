"""Scoring creation: the passing around a player, step 2.5 of the possession model, on games held
out.

The design is in the Possession model tab, under "Build steps and tests": step 2.5 is judged by
log loss on lineups with fewer than 50 earlier possessions together. Each game's context is built
from what was known at the run's cutoff, and the game's own chances are then read and scored
twice: as the draws stand without creation, and with what the passing around the player adds
(F3). What was chosen is in docs/decisions/2026-12-11-creation.md.

- ``TURNOVER``: whether each chance a player ended was a turnover. The reference is his own rate
  with the five defenders and the usage load (F1) in.
- ``ASSISTED``: whether each shot a player made was assisted. The reference is his own share for
  the zone.

Each is by log loss, over every chance and once more over the fives that had ended fewer than
``NEW_TOGETHER`` chances together before the game.
"""

from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import RATE_FEATURES, SHARE_FEATURES, Draw, Expected, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.lineups import NEW_TOGETHER, SEASONS, Chance, _losses, far_band, sorted_five
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.lineups import ASSISTED, CREATED, TURNOVER
from swish.features.offense import ON_THE_FLOOR, ZONES, garbage_time_rule
from swish.models import against, draws, laid_out, shares
from swish.models.lineups import (
    assisted_shift,
    created_of,
    creation_apart,
    creation_shifts,
    lineups_of,
    shifts,
)

# What each thing scored is, in words.
WORDS = {
    TURNOVER: "a turnover, of the chances a player ended",
    ASSISTED: "assisted, of the shots a player made",
}
# The features the scores read: the offense's rates, the shares beside the shooter, the defenders'
# steals and fouls, the usage load and creation. No other is built.
FEATURES = (*RATE_FEATURES, *SHARE_FEATURES, "D4", "D7", "F1", "F3")
STAGE = 2
_READ_AT = time(12)
# Where the passer of a make is in a row of ``queries.CHANCES_PLAYED`` without its game.
_ASSIST_AT = 2 + queries.CHANCE_COLUMNS

__all__ = [
    "FEATURES",
    "WORDS",
    "Passing",
    "creation_registry",
    "score_game",
    "walk_creation",
    "walk_creation_each",
]


def creation_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the features these scores read."""
    return registry_of(features, keep)


@dataclass
class Passing:
    """What a walk of creation gives.

    ``draws`` has, for each of ``CREATED``, the scores with creation in under ``players`` and the
    reference's under ``league``, and ``seldom`` the same over the chances of the fives that had
    ended fewer than ``NEW_TOGETHER`` chances together before the game's date. ``by`` has how
    often each was expected with creation in, how often without, and how often it happened, by
    the band of ``swish.backtest.lineups.far_bands`` that the passing around the player was in,
    against his usual.

    ``slopes`` are the slopes the games' contexts had, in the order of ``CREATED`` and with the
    feature's weight in, added up over the ``sloped`` games that had any. ``games`` counts the
    games walked, ``without_rates`` those whose context had no rate for the offense or no share
    beside the shooter, ``without_chances`` those with no chance loaded, and ``unplaced`` the
    chances left out for who was on the floor.
    """

    run: str
    draws: dict[str, Draw] = field(default_factory=lambda: {outcome: Draw() for outcome in CREATED})
    seldom: dict[str, Draw] = field(default_factory=lambda: {outcome: Draw() for outcome in CREATED})
    by: dict[str, defaultdict[str, Expected]] = field(
        default_factory=lambda: {outcome: defaultdict(Expected) for outcome in CREATED}
    )
    slopes: np.ndarray = field(default_factory=lambda: np.zeros(len(CREATED)))
    sloped: int = 0
    games: int = 0
    dates: int = 0
    without_rates: int = 0
    without_chances: int = 0
    unplaced: int = 0


def score_game(
    scored: Passing,
    day: date,
    context: Context,
    played: Sequence[Chance],
    together: Mapping[tuple[int, ...], int] | None = None,
) -> None:
    """Score one game's chances, each a row of ``queries.CHANCES_PLAYED`` without its game.
    ``together`` has how many chances each five had ended together before the game, by
    ``sorted_five``. Without it every five is taken as one that has seldom played together."""
    kept = []
    for five, defense, player_id, *rest in played:
        if (
            player_id is None
            or len(five) != ON_THE_FLOOR
            or len(set(five)) != ON_THE_FLOOR
            or player_id not in five
            or len(defense) != ON_THE_FLOOR
        ):
            scored.unplaced += 1
            continue
        kept.append((five, defense, player_id, *rest))
    if not kept:
        return
    rates, beside_the_shooter = draws.offense(context), shares.shares(context)
    if rates is None or beside_the_shooter is None:
        scored.without_rates += 1
        return
    player_ids = sorted({int(one) for five, defense, *_ in kept for one in (*five, *defense)})
    laid = laid_out.of(rates, beside_the_shooter, against.defense(context), player_ids)
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    five = np.array([[place_of[int(one)] for one in chance[0]] for chance in kept])
    defenders = np.array([[place_of[int(one)] for one in chance[1]] for chance in kept])
    shooter = np.array([place_of[int(chance[2])] for chance in kept])
    end_type = np.array([chance[3] for chance in kept])
    zone = np.array([ZONES.index(chance[5]) if chance[5] in ZONES else -1 for chance in kept])
    passed = np.array([chance[_ASSIST_AT] is not None for chance in kept])
    earlier = together or {}
    new = np.array([earlier.get(sorted_five(chance[0]), 0) < NEW_TOGETHER for chance in kept])
    teammates = five[five != shooter[:, None]].reshape(len(kept), ON_THE_FLOOR - 1)

    created = created_of(context, player_ids)
    if created.turnover or created.assisted:
        scored.slopes += (created.turnover, created.assisted)
        scored.sloped += 1
    before = shifts(lineups_of(context, player_ids), shooter, five)
    at = np.maximum(zone, 0)
    chances = {
        TURNOVER: (
            laid_out.turnover(laid, shooter, defenders, before + creation_shifts(created, shooter, five)).sum(
                axis=1
            ),
            laid_out.turnover(laid, shooter, defenders, before).sum(axis=1),
        ),
        ASSISTED: (
            1.0
            - laid_out.assist(laid, shooter, teammates, at, assisted_shift(created, shooter, five))[:, -1],
            1.0 - laid_out.assist(laid, shooter, teammates, at)[:, -1],
        ),
    }
    # The rows each is scored on, and what happened on each.
    rows = {
        TURNOVER: (np.ones(len(kept), dtype=bool), end_type == "turnover"),
        ASSISTED: ((end_type == "made_fg") & (zone >= 0), passed),
    }
    far = creation_apart(created, shooter, five)
    for outcome, (among, happened) in rows.items():
        if not among.any():
            continue
        with_it, without = chances[outcome]
        for draw, some in ((scored.draws[outcome], among), (scored.seldom[outcome], among & new)):
            if some.any():
                draw.add_losses(
                    day,
                    _losses(with_it[some], happened[some]),
                    _losses(without[some], happened[some]),
                    int(some.sum()),
                )
        for row in np.flatnonzero(among):
            scored.by[outcome][far_band(float(far[row]))].add(
                float(with_it[row]), float(without[row]), bool(happened[row])
            )


def walk_creation_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Passing]:
    """Score creation on every chance of the finished games from ``first`` to ``last``, date by
    date, each game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``creation_registry``, or any that builds the features scored. The registries share one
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

    every = [Passing(run) for _ in registries]
    fits: dict[Hashable, Any] = {}
    together: defaultdict[tuple[int, ...], int] = defaultdict(int)
    for place, game_date in enumerate(sorted(by_date)):
        contexts: list[dict[str, Context]] = [{} for _ in registries]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(contexts, registries, strict=True):
                        under[game_id] = context_from(known, registry, game_id, stage=STAGE)
                if not place and not together:
                    # What each five had ended together before the walk began.
                    season = max(context.game.season for context in contexts[0].values())
                    for five, count in known.rows(
                        queries.FIVES_TOGETHER,
                        [season - SEASONS + 1, season, game_date, *garbage_time_rule()],
                    ):
                        together[sorted_five(five)] = int(count)
        # Only now is the date's truth read.
        games = sorted(contexts[0])
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        played: defaultdict[str, list[Chance]] = defaultdict(list)
        with Known(db, after) as known:
            for game_id, *chance in known.rows(queries.CHANCES_PLAYED, [games, *garbage_time_rule()]):
                played[game_id].append(chance)
        for scored, under in zip(every, contexts, strict=True):
            for game_id in games:
                if game_id in played:
                    score_game(scored, game_date, under[game_id], played[game_id], together)
                else:
                    scored.without_chances += 1
            scored.games += len(games)
            scored.dates += 1
        # Only once the date is scored do its chances count as earlier ones.
        for chances in played.values():
            for five, *_ in chances:
                if len(five) == ON_THE_FLOOR:
                    together[sorted_five(five)] += 1
    return every


def walk_creation(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Passing:
    """Score creation under one registry, as ``walk_creation_each`` does under each of several."""
    [scored] = walk_creation_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return scored
