"""Scoring the game state (H1 and H2) on games held out: does the margin, with the time left, say how
a team scores beyond its ten players?

The design is in the Features tab, under "H. Game state". What was chosen is in
docs/decisions/2026-12-13-the-game-state.md.

Each game's context is built from what was known at the run's cutoff, with player impact (I3) and
the game state. The game's own stints are then read, as the feature reads them: regulation, five on
each side, garbage time left out. Each gives two rows, each team's points for each 100 possessions,
and each row is set against two expectations: the ten players' impacts with the feature's constant
and home edge, and the same with the game state's slope for the band of the clock times the margin
the team with the ball had as the stint started. The first is the reference the slopes have to
beat. A row counts by its possessions, and its loss is its squared miss times its hundreds of
possessions, which makes every row's expected loss the same.

What was expected and what happened are also shown by the margin of the team with the ball, before
the fourth quarter and in it.

**Garbage time** is scored apart: the game's stints from where both benches were emptied, as the
feature marks it (``swish.features.game_state.both_emptied``), each team's regulars counted over the
games walked before. Each row is set against the ten players with the game state, as above, and the
same with garbage time's points added, by the same squared miss. Garbage time's seconds for each
possession, over those of the same games' every stint, are set beside the feature's pace.
Garbage time is in docs/decisions/2026-12-13-garbage-time.md.
"""

from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.tendencies import Against
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.arithmetic import REGULATION_SECONDS
from swish.features.game_state import (
    BANDS,
    band_of,
    both_emptied,
    in_garbage_time,
    observed_of,
    per_point_name,
    seconds_a_possession,
)
from swish.features.known import Known
from swish.features.offense import garbage_time_rule
from swish.features.rotations import Regulars
from swish.features.team_strength import Impact

FEATURES = ("I3", "H1")
STAGE = 2
# The margin of the team with the ball as a stint started, in the bands it is shown by.
MARGINS = (-10, -3, 4, 11)
MARGIN_WORDS = ("11 or more behind", "4 to 10 behind", "within 3", "4 to 10 ahead", "11 or more ahead")
# The clock in two parts: before the fourth quarter and in it.
FOURTH = 2160.0
CLOCKS = ("before the fourth quarter", "the fourth quarter")
_READ_AT = time(12)


def game_state_registry(features: FeaturesSettings) -> Registry:
    """The registry with only player impact and the game state built."""
    return registry_of(features, FEATURES)


@dataclass(frozen=True)
class Stated:
    """What a game's context says: each player's offense and defense, the constant and home edge
    beyond them, and each band's slope, 0 where the feature gave none, with the margin cap, and
    garbage time's points and pace, None where it gave none."""

    impact: Impact
    constant: float
    home: float
    slopes: np.ndarray
    cap: float
    garbage: float | None = None
    garbage_pace: float | None = None


def stated_of(context: Context) -> Stated | None:
    """What a context has of the game state and of the players' impacts. None without the game
    state's constant, as before the league has a stint."""
    constant = context.number("H1", "beyond_the_players")
    home = context.number("H1", "home_edge")
    cap = context.number("H1", "margin_cap")
    if constant is None or home is None or cap is None:
        return None
    offense: dict[int, float] = {}
    defense: dict[int, float] = {}
    for value in context.of("I3"):
        if value.player_id is None or value.number is None:
            continue
        (offense if value.name == "offense_per_100" else defense)[value.player_id] = value.number
    slopes = [context.number("H1", per_point_name(band)) for band, _ in BANDS]
    return Stated(
        Impact(offense, defense, {}, (0.0, 0.0), 1),
        constant,
        home,
        np.array([0.0 if slope is None else slope for slope in slopes]),
        cap,
        context.number("H1", "garbage_time_points"),
        context.number("H1", "garbage_time_pace"),
    )


@dataclass
class GameStated:
    """What a walk of the game state gives. ``draw`` has the rows' losses with the game state under
    ``players`` and without it under ``league``. ``by`` has what was expected and what happened for
    each 100 possessions, by the clock and the margin's band, counted in possessions: ``teams``
    with the game state and ``league`` without. ``slopes`` are the latest context's, by band.

    ``garbage`` has garbage time's rows' losses with its points under ``players`` and with the game
    state alone under ``league``, from games whose context has garbage time. ``garbage_seconds``
    holds garbage time's seconds and possessions, and every stint's of the same games.
    ``garbage_now`` is the latest context's points and pace, and ``garbage_games`` counts the games
    whose two benches were emptied.

    ``games`` counts the games walked, ``without_numbers`` those whose context had no game state
    and ``without_stints`` those with no stint loaded.
    """

    run: str
    draw: Draw = field(default_factory=Draw)
    garbage: Draw = field(default_factory=Draw)
    garbage_seconds: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    garbage_now: tuple[float, float] | None = None
    garbage_games: int = 0
    regulars: Regulars = field(default_factory=Regulars)
    by: defaultdict[tuple[int, int], Against] = field(default_factory=lambda: defaultdict(Against))
    slopes: dict[str, float] = field(default_factory=dict)
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_stints: int = 0


def score_stints(scored: GameStated, day: date, stated: Stated, rows: Sequence[tuple[Any, ...]]) -> None:
    """Score one game's stints, as ``STINTS_PLAYED`` gives them."""
    observed = observed_of(stated.impact, rows)
    players = stated.constant + stated.home * observed.home
    capped = np.clip(observed.margins, -stated.cap, stated.cap)
    moved = players + stated.slopes[band_of(observed.seconds)] * capped
    for with_state, without, beyond, weight, margin, seconds in zip(
        moved, players, observed.beyond, observed.weights, observed.margins, observed.seconds, strict=True
    ):
        scored.draw.add_losses(
            day, float(weight * (beyond - with_state) ** 2), float(weight * (beyond - without) ** 2)
        )
        possessions = round(100 * float(weight))
        place = (int(seconds >= FOURTH), sum(int(margin) >= edge for edge in MARGINS))
        scored.by[place].add(
            float(with_state * possessions),
            float(without * possessions),
            float(beyond * possessions),
            possessions,
        )


def score_garbage(scored: GameStated, day: date, stated: Stated, rows: Sequence[tuple[Any, ...]]) -> None:
    """Score one game's garbage time, from its stints as ``EVERY_STINT_PLAYED`` gives them. The
    game's fives are added to each team's regulars either way."""
    starts = both_emptied(rows, scored.regulars)
    if not starts or stated.garbage is None or stated.garbage_pace is None:
        return
    scored.garbage_games += 1
    late = [row for row in rows if float(row[10]) > starts[row[0]]]
    held = scored.garbage_seconds
    for at, part in enumerate((late, rows)):
        seconds, possessions = seconds_a_possession(part)
        held[2 * at] += seconds
        held[2 * at + 1] += possessions
    observed = observed_of(stated.impact, in_garbage_time(rows, starts))
    capped = np.clip(observed.margins, -stated.cap, stated.cap)
    state = stated.constant + stated.home * observed.home + stated.slopes[band_of(observed.seconds)] * capped
    for without, beyond, weight in zip(state, observed.beyond, observed.weights, strict=True):
        scored.garbage.add_losses(
            day,
            float(weight * (beyond - without - stated.garbage) ** 2),
            float(weight * (beyond - without) ** 2),
        )
    scored.garbage_now = (stated.garbage, stated.garbage_pace)


def walk_game_state(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> GameStated:
    """Score the game state on the finished games from ``first`` to ``last``, date by date, each game
    from its context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``. ``registry`` is one from
    ``game_state_registry``, or any that builds I3 and H1. A date's stints are read only once its
    contexts are built, through the feature builder's reader opened the day after.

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

    scored = GameStated(run)
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        contexts: dict[str, Context] = {}
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    contexts[game_id] = context_from(known, registry, game_id, stage=STAGE)
        # Only now is the date's truth read.
        games = sorted(contexts)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            stints = known.rows(queries.STINTS_PLAYED, [games, *garbage_time_rule(), REGULATION_SECONDS])
            every = known.rows(queries.EVERY_STINT_PLAYED, [games, REGULATION_SECONDS])
        of_game: defaultdict[str, list[tuple[Any, ...]]] = defaultdict(list)
        for row in stints:
            of_game[row[0]].append(row)
        every_of: dict[str, list[tuple[Any, ...]]] = {}
        for row in every:
            every_of.setdefault(row[0], []).append(row)
        # In the order they were played, so each team's regulars are counted over its games before.
        for game_id, rows in every_of.items():
            stated = stated_of(contexts[game_id])
            if stated is not None:
                score_garbage(scored, game_date, stated, rows)
            else:
                both_emptied(rows, scored.regulars)
        for game_id in games:
            stated = stated_of(contexts[game_id])
            if stated is None:
                scored.without_numbers += 1
                continue
            if not of_game[game_id]:
                scored.without_stints += 1
                continue
            score_stints(scored, game_date, stated, of_game[game_id])
            scored.slopes = {
                band: float(slope) for (band, _), slope in zip(BANDS, stated.slopes, strict=True)
            }
            scored.games += 1
        scored.dates += 1
    return scored
