"""Scoring ball handling: part of step 2.5 of the possession model, on games held out.

The design is in the Features tab, under "C. Offense": ball handling (C11) is a candidate for
who takes over the ball when a primary handler is out. Each game's context is built from what
was known at the run's cutoff, and the chances the players ended in the game are then read, by
the five on offense, and set against it twice: with the five's usage strengths alone (C1), and
with the lean toward its ball handlers (C11). The first is the reference. What was chosen is in
docs/decisions/2026-12-11-ball-handling.md.

What is scored is which of the five ended each chance, by log loss among the five: over every
chance, and once more over those of the fives that had ended fewer than ``NEW_TOGETHER`` chances
together before the game. A chance charged to the team, or ended by a player who isn't one of
the five listed, is left out, with heaves and garbage time.
"""

from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import RATE_FEATURES, Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.lineups import NEW_TOGETHER, NO_SHARES, SEASONS, sorted_five
from swish.backtest.tendencies import Against, band_of
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import garbage_time_rule
from swish.models import draws, laid_out
from swish.models.handling import handling_of, leans

HANDLING = "ball handling"
FEATURES = (*RATE_FEATURES, "C11")
STAGE = 2
# How far a player's share of his five's chances was expected to move, in the bands what was
# expected is shown by.
BANDS = (-0.02, -0.005, 0.005, 0.02)
_READ_AT = time(12)

__all__ = [
    "BANDS",
    "FEATURES",
    "HANDLING",
    "Handled",
    "handling_registry",
    "score_game",
    "walk_handling",
    "walk_handling_each",
]

# What one five ended in a game: its players as they are listed, and how many chances each ended.
Ended = tuple[Sequence[int], Sequence[int]]


def handling_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the rates of a chance and ball handling built."""
    return registry_of(features, keep)


@dataclass
class Handled:
    """What a walk of ball handling gives.

    ``draw`` has the score: the five's strengths leaned toward its ball handlers under
    ``players``, and the strengths alone under ``league``. ``seldom`` has the same over the
    chances of the fives that had ended fewer than ``NEW_TOGETHER`` chances together before the
    game's date. ``by`` has the chances each player was expected to end under each and what he
    ended, by the band of ``BANDS`` his share was expected to move by: ``teams`` with the lean
    and ``league`` without, a row a player in a five's chance.

    ``slope`` adds up the slope of each game that had one and ``sloped`` counts them. ``games``
    counts the games walked, ``without_numbers`` those whose context had no rate to start from,
    and ``without_chances`` those with no chance loaded.
    """

    run: str
    draw: Draw = field(default_factory=Draw)
    seldom: Draw = field(default_factory=Draw)
    by: defaultdict[int, Against] = field(default_factory=lambda: defaultdict(Against))
    slope: float = 0.0
    sloped: int = 0
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_chances: int = 0


def score_game(
    scored: Handled,
    day: date,
    context: Context,
    played: Sequence[Ended],
    together: Mapping[tuple[int, ...], int] | None = None,
) -> bool:
    """Score one game's chances, by the five on offense. ``together`` has how many chances each
    five had ended together before the game, by ``sorted_five``. Without it every five is taken
    as one that has seldom played together. False where the context has no rate to start from."""
    rates = draws.offense(context)
    if rates is None:
        return False
    player_ids = sorted({int(one) for five, _ in played for one in five})
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    laid = laid_out.of(rates, NO_SHARES, None, player_ids)
    given = handling_of(context, player_ids)
    if given.effect:
        scored.slope += given.effect
        scored.sloped += 1
    fives = np.array([[place_of[int(one)] for one in five] for five, _ in played])
    ended = np.array([counts for _, counts in played], dtype=float)
    # Among the five: a chance charged to the team isn't one of these.
    alone = laid_out.who_ends(laid, fives)[:, :-1]
    moved = laid_out.who_ends(laid, fives, leans(given, fives))[:, :-1]
    alone = alone / alone.sum(axis=1, keepdims=True)
    moved = moved / moved.sum(axis=1, keepdims=True)
    earlier = together or {}
    for row, (five, _) in enumerate(played):
        chances = int(ended[row].sum())
        if not chances:
            continue
        losses = (
            float(-(ended[row] * np.log(moved[row])).sum()),
            float(-(ended[row] * np.log(alone[row])).sum()),
        )
        scored.draw.add_losses(day, *losses, chances)
        if earlier.get(sorted_five(five), 0) < NEW_TOGETHER:
            scored.seldom.add_losses(day, *losses, chances)
        for place in range(fives.shape[1]):
            band = band_of(float(moved[row, place] - alone[row, place]), BANDS)
            scored.by[band].add(
                float(moved[row, place]) * chances,
                float(alone[row, place]) * chances,
                float(ended[row, place]),
                chances,
            )
    return True


def walk_handling_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Handled]:
    """Score ball handling on the finished games from ``first`` to ``last``, date by date, each
    game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``handling_registry``, or any that builds the features scored. The registries share one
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

    every = [Handled(run) for _ in registries]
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
        counted: defaultdict[str, dict[tuple[int, ...], list[int]]] = defaultdict(dict)
        with Known(db, after) as known:
            for game_id, five, player_id, count in known.rows(
                queries.ENDED_BY_FIVES_PLAYED, [games, *garbage_time_rule()]
            ):
                listed = tuple(int(one) for one in five)
                # A free throw can be shot by a player sent on for it, who was in no five.
                if int(player_id) in listed and len(set(listed)) == len(listed):
                    mine = counted[game_id].setdefault(listed, [0] * len(listed))
                    mine[listed.index(int(player_id))] += int(count)
            ended = known.rows(queries.FIVES_PLAYED, [games, *garbage_time_rule()])
        for scored, under in zip(every, contexts, strict=True):
            for game_id in games:
                played = list(counted.get(game_id, {}).items())
                if played and not score_game(scored, game_date, under[game_id], played, together):
                    scored.without_numbers += 1
            scored.games += len(games)
            scored.dates += 1
            scored.without_chances += len(set(games) - set(counted))
        # Only once the date is scored do its chances count as earlier ones.
        for five, count in ended:
            together[sorted_five(five)] += int(count)
    return every


def walk_handling(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Handled:
    """Score ball handling under one registry, as ``walk_handling_each`` does under each of
    several."""
    [scored] = walk_handling_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return scored
