"""Scoring the five on offense: the first part of step 2.5 of the possession model, on chances
held out.

The design is in the Possession model tab, under "Lineup effects" and "Build steps and tests": an
adjustment is kept only where it improves the log loss of the draw it moves. Each game's context
is built from what was known at the run's cutoff, and the game's own chances are then read. Five
things are scored, the five the slopes were fitted for (``swish.features.lineups.OUTCOMES``):

- whether a field goal attempt in the half court was a three,
- whether a two in the half court was at the rim,
- whether a shot at the rim that drew no foul went in,
- whether one from elsewhere did,
- whether a chance a player ended was a turnover.

Each is scored four times on the same chances: from the player's own rate with the five defenders
in, which is the reference, and then with the usage load (F1) in as well, with spacing (F2) in,
and with both. Beside the scores is how often each was expected and how often it happened, by how
far the five was from what the player usually has, which is where an adjustment shows.

**The fives that have seldom played together** are scored once more by themselves, which is the
design's test for this step: "log loss on lineups with fewer than 50 earlier possessions
together". A five is one of them while it has ended fewer than ``NEW_TOGETHER`` chances together
on offense, this season and last, before the date of the game. The count is read once, as of the
walk's first date, and kept up from the chances the walk reads.

The five on the floor are the five who were, as in ``swish.backtest.draws``, and heaves and
garbage time are left out. A chance whose player wasn't one of five on offense, or whose defense
had other than five, is left out.
"""

from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import DEFENSE_FEATURES, EFFECT_BANDS, RATE_FEATURES, Draw, Expected, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.lineups import OTHER_MAKE, OUTCOMES, RIM, RIM_MAKE, THREE, TURNOVER
from swish.features.offense import ON_THE_FLOOR, ZONES, garbage_time_rule
from swish.features.offense import RIM as AT_THE_RIM
from swish.features.shares import BLOCK_ZONES
from swish.models import against, draws, laid_out
from swish.models.draws import value_of
from swish.models.lineups import Lineups, apart, lineups_of, load_alone, shifts, spacing_alone
from swish.models.shares import PlayerShares, Shares

LOAD, SPACING, BOTH = "the usage load", "spacing", "both"
VERSIONS = (LOAD, SPACING, BOTH)
# What each outcome is, in words.
WORDS = {
    THREE: "a three, of the attempts in the half court",
    RIM: "at the rim, of the twos in the half court",
    RIM_MAKE: "a make, of the shots at the rim that drew no foul",
    OTHER_MAKE: "a make, of the shots from elsewhere that drew no foul",
    TURNOVER: "a turnover, of the chances a player ended",
}
# The features the scores read: the offense's rates, the five defenders' and the two of the five
# on offense. No other is built.
LINEUP_FEATURES = (*RATE_FEATURES, *DEFENSE_FEATURES, "F1", "F2")
# Who is credited beside the shooter isn't scored here, so those features aren't built, and the
# rates are laid out beside shares of nothing.
_NO_SHARE = PlayerShares((0.0,) * len(ZONES), 0.0, 0.0, 0.0, (0.0,) * len(BLOCK_ZONES))
NO_SHARES = Shares({}, _NO_SHARE, 0.0, 0.0)
STAGE = 2
# A five has seldom played together while it has ended fewer chances than this on offense, over
# this many seasons.
NEW_TOGETHER = 50
SEASONS = 2
_READ_AT = time(12)
_THREES = np.array([value_of(zone) == 3 for zone in ZONES])
_RIM_AT = ZONES.index(AT_THE_RIM)

__all__ = [
    "BOTH",
    "LINEUP_FEATURES",
    "LOAD",
    "NEW_TOGETHER",
    "NO_SHARES",
    "SPACING",
    "VERSIONS",
    "WORDS",
    "Beside",
    "far_band",
    "far_bands",
    "lineups_registry",
    "score_game",
    "sorted_five",
    "walk_lineups",
]


def far_bands() -> tuple[str, ...]:
    """The bands of how far a five is from a player's usual, in words, from the furthest below."""
    far, near = EFFECT_BANDS[-1], EFFECT_BANDS[-2]
    return (
        f"{far:g} or more below",
        f"{near:g} to {far:g} below",
        f"within {near:g}",
        f"{near:g} to {far:g} above",
        f"{far:g} or more above",
    )


def far_band(apart: float) -> str:
    """The band a five's distance from a player's usual falls in, in words."""
    return far_bands()[sum(apart >= edge for edge in EFFECT_BANDS)]


def lineups_registry(features: FeaturesSettings) -> Registry:
    """The registry with only the features these scores read."""
    return registry_of(features, LINEUP_FEATURES)


@dataclass
class Beside:
    """What a walk of the five on offense gives.

    ``draws`` has, for each outcome and each of ``VERSIONS``, the scores with that version in
    under ``players`` and the reference's under ``league``. ``by`` has, for each outcome and for
    ``LOAD`` and ``SPACING``, how often it was expected with that one in, how often without, and
    how often it happened, by the band of ``far_bands`` that the five's distance from the
    player's usual was in.

    ``seldom`` has the same scores as ``draws`` over the chances of the fives that had ended fewer
    than ``NEW_TOGETHER`` chances together before the game's date.

    ``load_slopes`` and ``room_slopes`` are the slopes the games' contexts had, in the order of
    ``OUTCOMES`` and with each feature's weight in, added up over the ``sloped`` games that had
    any. ``games`` counts the games walked, ``without_rates`` those whose context had no rate for
    the offense, ``without_chances`` those with no chance loaded, and ``unplaced`` the chances left
    out for who was on the floor.
    """

    run: str
    draws: dict[tuple[str, str], Draw] = field(
        default_factory=lambda: {(outcome, version): Draw() for outcome in OUTCOMES for version in VERSIONS}
    )
    seldom: dict[tuple[str, str], Draw] = field(
        default_factory=lambda: {(outcome, version): Draw() for outcome in OUTCOMES for version in VERSIONS}
    )
    by: dict[tuple[str, str], defaultdict[str, Expected]] = field(
        default_factory=lambda: {
            (outcome, part): defaultdict(Expected) for outcome in OUTCOMES for part in (LOAD, SPACING)
        }
    )
    load_slopes: np.ndarray = field(default_factory=lambda: np.zeros(len(OUTCOMES)))
    room_slopes: np.ndarray = field(default_factory=lambda: np.zeros(len(OUTCOMES)))
    sloped: int = 0
    games: int = 0
    dates: int = 0
    without_rates: int = 0
    without_chances: int = 0
    unplaced: int = 0


# One chance as ``queries.CHANCES_PLAYED`` gives it, after the game.
Chance = Sequence[Any]


def _losses(chance: np.ndarray, happened: np.ndarray) -> float:
    """The penalties for the chance given to what happened, added up."""
    given = np.where(happened, chance, 1.0 - chance)
    return float(-np.log(np.clip(given, PROBABILITY_FLOOR, 1.0 - PROBABILITY_FLOOR)).sum())


def _chances_of(
    laid: laid_out.LaidOut,
    shooter: np.ndarray,
    defenders: np.ndarray,
    in_transition: np.ndarray,
    beside: np.ndarray | None,
) -> dict[str, np.ndarray]:
    """The chance of each outcome on every chance, as the draws give it."""
    mix = laid_out.zones(laid, shooter, defenders, in_transition, beside)
    made = laid_out.makes(laid, shooter, defenders, beside)
    threes = mix[:, _THREES].sum(axis=1)
    twos = 1.0 - threes
    return {
        THREE: threes,
        RIM: np.where(twos > 0, mix[:, _RIM_AT] / np.where(twos > 0, twos, 1.0), 0.0),
        RIM_MAKE: made[:, _RIM_AT],
        # Read at each chance's own zone below.
        OTHER_MAKE: made,
        TURNOVER: laid_out.turnover(laid, shooter, defenders, beside).sum(axis=1),
    }


def sorted_five(five: Sequence[int]) -> tuple[int, ...]:
    """A five as it is counted: its players in order."""
    return tuple(sorted(int(one) for one in five))


def score_game(
    scored: Beside,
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
    player_ids = sorted({int(one) for five, defense, *_ in kept for one in (*five, *defense)})
    rates = draws.offense(context)
    if rates is None:
        scored.without_rates += 1
        return
    laid = laid_out.of(rates, NO_SHARES, against.defense(context), player_ids)
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    five = np.array([[place_of[int(one)] for one in chance[0]] for chance in kept])
    defenders = np.array([[place_of[int(one)] for one in chance[1]] for chance in kept])
    shooter = np.array([place_of[int(chance[2])] for chance in kept])
    end_type = np.array([chance[3] for chance in kept])
    zone = np.array([ZONES.index(chance[5]) if chance[5] in ZONES else -1 for chance in kept])
    is_made = np.array([bool(chance[6]) for chance in kept])
    fouled = np.array([bool(chance[7]) for chance in kept])
    in_transition = np.array([bool(chance[8]) for chance in kept])
    earlier = together or {}
    new = np.array([earlier.get(sorted_five(chance[0]), 0) < NEW_TOGETHER for chance in kept])

    shot = np.isin(end_type, ("made_fg", "missed_fg")) & (zone >= 0)
    a_three = shot & _THREES[np.maximum(zone, 0)]
    at_rim = shot & (zone == _RIM_AT)
    # The rows each outcome is scored on, and what happened on each.
    rows = {
        THREE: (shot & ~in_transition, a_three),
        RIM: (shot & ~in_transition & ~a_three, at_rim),
        RIM_MAKE: (at_rim & ~fouled, is_made),
        OTHER_MAKE: (shot & ~at_rim & ~fouled, is_made),
        TURNOVER: (np.ones(len(kept), dtype=bool), end_type == "turnover"),
    }

    given = lineups_of(context, player_ids)
    if given.load.any() or given.room.any():
        scored.load_slopes += given.load
        scored.room_slopes += given.room
        scored.sloped += 1
    versions: dict[str, Lineups] = {LOAD: load_alone(given), SPACING: spacing_alone(given), BOTH: given}
    alone = _chances_of(laid, shooter, defenders, in_transition, None)
    far = dict(zip((LOAD, SPACING), apart(given, shooter, five), strict=True))
    every = np.arange(len(kept))
    for version, lineup in versions.items():
        moved = _chances_of(laid, shooter, defenders, in_transition, shifts(lineup, shooter, five))
        for outcome, (among, happened) in rows.items():
            if not among.any():
                continue
            with_it, without = moved[outcome], alone[outcome]
            if outcome == OTHER_MAKE:
                with_it, without = with_it[every, np.maximum(zone, 0)], without[every, np.maximum(zone, 0)]
            scored.draws[outcome, version].add_losses(
                day,
                _losses(with_it[among], happened[among]),
                _losses(without[among], happened[among]),
                int(among.sum()),
            )
            if (among & new).any():
                scored.seldom[outcome, version].add_losses(
                    day,
                    _losses(with_it[among & new], happened[among & new]),
                    _losses(without[among & new], happened[among & new]),
                    int((among & new).sum()),
                )
            if version == BOTH:
                continue
            for row in np.flatnonzero(among):
                scored.by[outcome, version][far_band(float(far[version][row]))].add(
                    float(with_it[row]), float(without[row]), bool(happened[row])
                )


def walk_lineups(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Beside:
    """Score the five on offense on every chance of the finished games from ``first`` to
    ``last``, date by date, each game from its context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``lineups_registry``. A date's chances are read only once its contexts are built, through the
    feature builder's reader opened the day after.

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

    scored = Beside(run)
    fits: dict[Hashable, Any] = {}
    together: defaultdict[tuple[int, ...], int] = defaultdict(int)
    for place, game_date in enumerate(sorted(by_date)):
        contexts: dict[str, Context] = {}
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    contexts[game_id] = context_from(known, registry, game_id, stage=STAGE)
                if not place and not together:
                    # What each five had ended together before the walk began.
                    season = max(context.game.season for context in contexts.values())
                    for five, count in known.rows(
                        queries.FIVES_TOGETHER,
                        [season - SEASONS + 1, season, game_date, *garbage_time_rule()],
                    ):
                        together[sorted_five(five)] = int(count)
        # Only now is the date's truth read.
        games = sorted(contexts)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        played: defaultdict[str, list[Chance]] = defaultdict(list)
        with Known(db, after) as known:
            for game_id, *chance in known.rows(queries.CHANCES_PLAYED, [games, *garbage_time_rule()]):
                played[game_id].append(chance)
        for game_id in games:
            if game_id in played:
                score_game(scored, game_date, contexts[game_id], played[game_id], together)
            else:
                scored.without_chances += 1
        # Only once the date is scored do its chances count as earlier ones.
        for chances in played.values():
            for five, *_ in chances:
                if len(five) == ON_THE_FLOOR:
                    together[sorted_five(five)] += 1
        scored.games += len(games)
        scored.dates += 1
    return scored
