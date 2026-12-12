"""Who takes over the ball in a five that has less of it than usual: step 2.5 of the possession
model, for ball handling.

The design is in the Features tab, under "C. Offense": ball handling (C11) is a candidate that
estimates who takes over the ball when a primary handler is out. Who ends a chance is each
player's usage strength over the sum of his five's, so when a high-usage player sits every
teammate's share rises in proportion. This leans the shares toward the players who have the ball
most. The choices the design left open are in docs/decisions/2026-12-11-ball-handling.md.

``handling_of`` reads a context once and lays the numbers out by place, as
``swish.models.laid_out`` lays the rates out. ``leans`` then gives, for many chances at once,
what is added to the log of each of the five's strengths: the slope, times how far the player's
touches are from the league's, times how far the five's sum of touches is below the sum he
usually plays in, times the weight. ``swish.models.laid_out.who_ends`` takes it as its last
argument.

Nothing leans where it can't be sized. A player the context says nothing of has the league's
touches, and one with no usual sum, as one who hasn't played this season, isn't moved. A context
built without C11 has no slope, and every lean is 0.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.shares import LINEUP_WEIGHT
from swish.models.errors import ModelError

__all__ = ["Handling", "handling_of", "leans", "short_of_touches"]

# No player's strength is taken to be multiplied or divided by more than e to this.
_MOST = 1.0


@dataclass(frozen=True)
class Handling:
    """What ball handling leans a chance by, for some players, by place. ``touches`` is each
    player's touches for each minute over the league's, 1 for one the context says nothing of.
    ``usual`` is the sum of that over the fives he usually plays in, not a number where the
    context hasn't one. ``effect`` is the slope and ``weight`` how much of it is used."""

    player_ids: tuple[int, ...]
    touches: np.ndarray
    usual: np.ndarray
    effect: float
    weight: float


def handling_of(context: Context, player_ids: Sequence[int]) -> Handling:
    """What the context says of these players' touches and of the sums they usually play in, by
    place. A context without C11 gives a slope and a weight of 0."""
    ids = tuple(int(player_id) for player_id in player_ids)
    league = context.number("C11", "league_touches")
    touches: dict[int, float] = {}
    usual: dict[int, float] = {}
    for value in context.of("C11"):
        if value.number is None or value.player_id is None:
            continue
        if value.name == "touches" and league:
            touches[value.player_id] = value.number / league
        elif value.name == "usual_touches":
            usual[value.player_id] = value.number
    return Handling(
        ids,
        np.array([touches.get(player_id, 1.0) for player_id in ids], dtype=float),
        np.array([usual.get(player_id, np.nan) for player_id in ids], dtype=float),
        context.number("C11", "handling_effect") or 0.0,
        context.number("C11", LINEUP_WEIGHT) or 0.0,
    )


def _fives(five: np.ndarray, name: str) -> np.ndarray:
    five = np.asarray(five)
    if five.ndim != 2 or five.shape[1] != 5:
        raise ModelError(
            f"{name} was handed fives of shape {five.shape}. It takes five places for each chance."
        )
    return five


def short_of_touches(given: Handling, five: np.ndarray) -> np.ndarray:
    """How far each five's sum of touches is below the sum each of its players usually plays in:
    n by 5, for n fives of places in ``given.player_ids``. Nothing for a player with no usual
    sum.

    Raises ModelError if ``five`` isn't five places for each chance.
    """
    five = _fives(five, "short_of_touches")
    summed = given.touches[five].sum(axis=1, keepdims=True)
    short: np.ndarray = np.nan_to_num(given.usual[five] - summed)
    return short


def leans(given: Handling, five: np.ndarray) -> np.ndarray:
    """What is added to the log of each player's usage strength in each of n fives: n by 5, in
    the order of each five. The slope, times how far his touches are from the league's, times how
    short the five is of the sum he usually plays in, times the weight, held within ``_MOST``.

    Raises ModelError if ``five`` isn't five places for each chance.
    """
    five = _fives(five, "leans")
    apart = (given.touches[five] - 1.0) * short_of_touches(given, five)
    moved: np.ndarray = np.clip(given.weight * given.effect * apart, -_MOST, _MOST)
    return moved
