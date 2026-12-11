"""Scoring lineup pace: part of step 2.3 of the possession model, on games held out.

The design is in the Features tab, under "F. Lineup and matchup": lineup pace (F8) is for the
possessions of a lineup that isn't the team's usual one. Each game's context is built from what
was known at the run's cutoff, and the game's own first chances are then read, by the five on
offense, and set against it twice: with the two teams' pace alone (E1), and with what the five
adds to it (F8). The first is the reference. What was chosen is in
docs/decisions/2026-12-11-lineup-pace.md.

What is scored is how many seconds each first chance took, by squared error: over every first
chance, and once more over those of the fives that had ended fewer than ``NEW_TOGETHER`` chances
together before the game. A five's first chances in a game are scored together, from their mean,
which sets the two versions apart exactly as scoring each chance would. A first chance is as pace
counts it, garbage time in, and one with other than five listed on offense is left out.
"""

from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.lineups import NEW_TOGETHER, SEASONS, sorted_five
from swish.backtest.tendencies import FEATURES as TENDENCIES
from swish.backtest.tendencies import Against, band_of
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import garbage_time_rule
from swish.models.lineup_pace import lineup_pace_of, more_seconds
from swish.models.tempo import Tempo, first_chance_seconds, tempo

LINEUP_PACE = "lineup pace"
FEATURES = (*TENDENCIES, "F8")
STAGE = 2
# How many seconds the five was expected to add to a first chance, in the bands what was expected
# is shown by.
BANDS = (-0.4, -0.15, 0.15, 0.4)
_READ_AT = time(12)

__all__ = [
    "BANDS",
    "FEATURES",
    "LINEUP_PACE",
    "Paced",
    "lineup_pace_registry",
    "score_game",
    "walk_lineup_pace",
    "walk_lineup_pace_each",
]

# A five's first chances in a game, a row of ``queries.FIRST_CHANCES_BY_FIVES_PLAYED`` without its
# game: the team with the ball, the team defending, the five on offense, how many first chances
# and the seconds they took between them.
FirstChances = tuple[int, int, Sequence[int], int, float]


def lineup_pace_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only a team's tendencies and lineup pace built."""
    return registry_of(features, keep)


@dataclass
class Paced:
    """What a walk of lineup pace gives.

    ``draw`` has the score: the five's seconds added to the two teams' pace under ``players``,
    and the teams' pace alone under ``league``. ``seldom`` has the same over the first chances of
    the fives that had ended fewer than ``NEW_TOGETHER`` chances together before the game's date.
    ``by`` has the seconds expected under each and what they were, by the band of ``BANDS`` the
    five was expected to add: ``teams`` with it in and ``league`` without, a row a first chance.

    ``games`` counts the games walked, ``without_numbers`` those whose context had no league
    number to start from, and ``without_chances`` those with no first chance loaded.
    """

    run: str
    draw: Draw = field(default_factory=Draw)
    seldom: Draw = field(default_factory=Draw)
    by: defaultdict[int, Against] = field(default_factory=lambda: defaultdict(Against))
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_chances: int = 0


def score_game(
    scored: Paced,
    day: date,
    given: Tempo,
    context: Context,
    played: Sequence[FirstChances],
    together: Mapping[tuple[int, ...], int] | None = None,
) -> None:
    """Score one game's first chances, by the five on offense. ``together`` has how many chances
    each five had ended together before the game, by ``sorted_five``. Without it every five is
    taken as one that has seldom played together."""
    player_ids = sorted({int(one) for _, _, five, *_ in played for one in five})
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    paced = lineup_pace_of(context, player_ids)
    earlier = together or {}
    for offense_team, defense_team, five, chances, seconds in played:
        if not chances:
            continue
        more = float(more_seconds(paced, offense_team, np.array([[place_of[int(one)] for one in five]]))[0])
        usual = first_chance_seconds(given, offense_team, defense_team)
        expected = first_chance_seconds(given, offense_team, defense_team, more)
        took = seconds / chances
        losses = chances * (expected - took) ** 2, chances * (usual - took) ** 2
        scored.draw.add_losses(day, *losses, chances)
        if earlier.get(sorted_five(five), 0) < NEW_TOGETHER:
            scored.seldom.add_losses(day, *losses, chances)
        scored.by[band_of(expected - usual, BANDS)].add(expected * chances, usual * chances, seconds, chances)


def walk_lineup_pace_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Paced]:
    """Score lineup pace on the finished games from ``first`` to ``last``, date by date, each game
    from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``lineup_pace_registry``, or any that builds the features scored. The registries share one
    reader. A date's first chances are read only once its contexts are built, through the feature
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

    every = [Paced(run) for _ in registries]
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
        played: defaultdict[str, list[FirstChances]] = defaultdict(list)
        with Known(db, after) as known:
            for game_id, offense_team, defense_team, five, chances, seconds in known.rows(
                queries.FIRST_CHANCES_BY_FIVES_PLAYED, [games]
            ):
                played[game_id].append(
                    (
                        int(offense_team),
                        int(defense_team),
                        [int(player) for player in five],
                        int(chances),
                        float(seconds),
                    )
                )
            ended = known.rows(queries.FIVES_PLAYED, [games, *garbage_time_rule()])
        for scored, under in zip(every, contexts, strict=True):
            for game_id in games:
                given = tempo(under[game_id])
                if given is None:
                    scored.without_numbers += 1
                elif game_id in played:
                    score_game(scored, game_date, given, under[game_id], played[game_id], together)
            scored.games += len(games)
            scored.dates += 1
            scored.without_chances += len(set(games) - set(played))
        # Only once the date is scored do its chances count as earlier ones.
        for five, count in ended:
            together[sorted_five(five)] += int(count)
    return every


def walk_lineup_pace(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Paced:
    """Score lineup pace under one registry, as ``walk_lineup_pace_each`` does under each of
    several."""
    [scored] = walk_lineup_pace_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return scored
