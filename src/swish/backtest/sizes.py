"""Scoring rebounding size: part of step 2.5 of the possession model, on games held out.

The design is in the Possession model tab, under "Build steps and tests": step 2.5 is judged by
log loss on lineups with fewer than 50 earlier possessions together. Each game's context is built
from what was known at the run's cutoff, and the game's own rebounded misses are then read and
set against it twice: with the ten players' rebounding shares alone (C10, D6), and with what the
two fives' combined rebounding and their heights add to them (F5). The first is the reference.
What was chosen is in docs/decisions/2026-12-11-rebounding-size.md.

What is scored is whether each rebounded miss went to the offense, to a player or to the team, by
log loss: over every miss, and once more over the misses of the fives on offense that had ended
fewer than ``NEW_TOGETHER`` chances together before the game. A miss with other than five listed
on a side is left out, with heaves and garbage time, as the rebounding shares leave them out. The
shares beside the shooter and F5 are all that is built.
"""

from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import SHARE_FEATURES, Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.lineups import NEW_TOGETHER, SEASONS, sorted_five
from swish.backtest.tendencies import Against, _loss, band_of
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import garbage_time_rule
from swish.features.sizes import SIZED
from swish.models import shares
from swish.models.crashing import to_the_offense
from swish.models.shares import OFFENSIVE, Shares
from swish.models.sizes import Sizes, more_offensive, sizes_of, strengths, taller

SIZES = "rebounding size"
FEATURES = (*SHARE_FEATURES, "F5")
STAGE = 2
# How far from what the players' shares give the two fives' sizes were expected to move the
# offense's share of the rebounds, in the bands what was expected is shown by.
BANDS = (-0.03, -0.01, 0.01, 0.03)
_READ_AT = time(12)

__all__ = [
    "BANDS",
    "FEATURES",
    "SIZES",
    "Rebounded",
    "score_game",
    "sizes_registry",
    "walk_sizes",
    "walk_sizes_each",
]

# A game's rebounded misses by who was on the floor, a row of ``queries.REBOUNDS_PLAYED`` without
# its game and its teams: the five on offense, the five on defense, how many misses were
# rebounded and how many of them the offense got.
Misses = tuple[Sequence[int], Sequence[int], int, int]


def sizes_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the shares beside the shooter and rebounding size built."""
    return registry_of(features, keep)


@dataclass
class Rebounded:
    """What a walk of rebounding size gives.

    ``draw`` has the score: the two fives' sizes added to the players' shares under ``players``,
    and the players' shares alone under ``league``. ``seldom`` has the same over the misses of
    the fives on offense that had ended fewer than ``NEW_TOGETHER`` chances together before the
    game's date. ``by`` has what was expected under each and what happened, by the band of
    ``BANDS`` the sizes were expected to move the offense's share by: ``teams`` with them in and
    ``league`` without, a row a rebounded miss.

    ``slopes`` are the slopes the games' contexts had, in the order of
    ``swish.features.sizes.SIZED`` and with the feature's weight in, added up over the ``sloped``
    games that had any. ``games`` counts the games walked, ``without_numbers`` those whose
    context had no league share to start from, and ``without_rebounds`` those with no rebounded
    miss loaded.
    """

    run: str
    draw: Draw = field(default_factory=Draw)
    seldom: Draw = field(default_factory=Draw)
    by: defaultdict[int, Against] = field(default_factory=lambda: defaultdict(Against))
    slopes: np.ndarray = field(default_factory=lambda: np.zeros(len(SIZED)))
    sloped: int = 0
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_rebounds: int = 0


def score_game(
    scored: Rebounded,
    day: date,
    given: Shares,
    context: Context,
    played: Sequence[Misses],
    together: Mapping[tuple[int, ...], int] | None = None,
) -> None:
    """Score one game's rebounded misses, by who was on the floor. ``together`` has how many
    chances each five had ended together on offense before the game, by ``sorted_five``. Without
    it every five is taken as one that has seldom played together."""
    player_ids = sorted({int(one) for offense, defense, *_ in played for one in (*offense, *defense)})
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    sizes: Sizes = sizes_of(context, player_ids)
    if sizes.offense or sizes.defense or sizes.height:
        scored.slopes += (sizes.offense, sizes.defense, sizes.height)
        scored.sloped += 1
    earlier = together or {}
    for offense, defense, rebounded, got in played:
        chances = shares.rebound(given, offense, defense)
        alone = sum(chance for (side, _), chance in chances.items() if side == OFFENSIVE)
        inches = taller(
            sizes,
            np.array([[place_of[int(one)] for one in offense]]),
            np.array([[place_of[int(one)] for one in defense]]),
        )
        more = float(more_offensive(sizes, *strengths(given, offense, defense), inches)[0])
        moved = to_the_offense(alone, more)
        losses = _loss(moved, got, rebounded), _loss(alone, got, rebounded)
        scored.draw.add_losses(day, *losses, rebounded)
        if earlier.get(sorted_five(offense), 0) < NEW_TOGETHER:
            scored.seldom.add_losses(day, *losses, rebounded)
        scored.by[band_of(moved - alone, BANDS)].add(moved * rebounded, alone * rebounded, got, rebounded)


def walk_sizes_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Rebounded]:
    """Score rebounding size on the finished games from ``first`` to ``last``, date by date, each
    game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``sizes_registry``, or any that builds the features scored. The registries share one reader.
    A date's rebounds are read only once its contexts are built, through the feature builder's
    reader opened the day after.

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

    every = [Rebounded(run) for _ in registries]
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
        played: defaultdict[str, list[Misses]] = defaultdict(list)
        with Known(db, after) as known:
            for game_id, _, _, offense, defense, rebounded, got in known.rows(
                queries.REBOUNDS_PLAYED, [games, *garbage_time_rule()]
            ):
                played[game_id].append(
                    (
                        [int(player) for player in offense],
                        [int(player) for player in defense],
                        int(rebounded),
                        int(got),
                    )
                )
            ended = known.rows(queries.FIVES_PLAYED, [games, *garbage_time_rule()])
        for scored, under in zip(every, contexts, strict=True):
            for game_id in games:
                given = shares.shares(under[game_id])
                if given is None:
                    scored.without_numbers += 1
                elif game_id in played:
                    score_game(scored, game_date, given, under[game_id], played[game_id], together)
            scored.games += len(games)
            scored.dates += 1
            scored.without_rebounds += len(set(games) - set(played))
        # Only once the date is scored do its chances count as earlier ones.
        for five, count in ended:
            together[sorted_five(five)] += int(count)
    return every


def walk_sizes(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Rebounded:
    """Score rebounding size under one registry, as ``walk_sizes_each`` does under each of
    several."""
    [scored] = walk_sizes_each(db, first, last, run, [registry], season_types=season_types, holdout=holdout)
    return scored
