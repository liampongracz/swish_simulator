"""The player's night: one swing in usage and one in accuracy for each player, for the whole of a
simulated game. The third of the five layers of a projection's range, and the first part of step
2.6b of the possession model.

The design is in the Possession model tab, under "Ranges". What was chosen here is in
docs/decisions/2026-12-11-the-players-night.md.

The draws of a simulated game already give a player good nights and bad ones. His real nights are
further apart than that, and by how much is C13: the standard deviation, from one game to the
next, of the log of his usage strength and of the log odds that his attempt goes in.
``swings_of`` reads them once for a context and lays them out by place, as
``swish.models.laid_out`` lays the rates out.

For each simulated game the simulator draws two standard normal numbers for each player, and:

- ``nights`` turns them into what the player's strength is multiplied by that night and what is
  added to the log odds of his makes. The multiplier's average is 1, so his average strength
  doesn't move.
- ``on_the_night`` gives the laid-out rates of that one night: every strength multiplied, and
  the accuracy from every zone moved by the same shift. Every other rate is as it was.

A player with more of the ball one night leaves less for his teammates, which the draw of who
ends a chance does by itself, as the strengths are shared out among the five on the floor.

A swing of s widens a count whose binomial spread is v by about s squared times v squared, which
is how C13 is measured and how ``swish.backtest.swings`` scores it.

The shift of the log odds moves the average accuracy by a hair, since a chance isn't a straight
line in its log odds: under a thousandth for the swings the league has.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.features.swings import ACCURACY_SWING, USAGE_SWING
from swish.models.errors import ModelError
from swish.models.laid_out import LaidOut, shifted

__all__ = ["Swings", "nights", "of_the_league", "on_the_night", "swings_of"]


@dataclass(frozen=True)
class Swings:
    """The swings of some players, by place: ``usage`` and ``accuracy`` have one for each of
    ``player_ids``, in their order, with the league's beside them."""

    player_ids: tuple[int, ...]
    usage: np.ndarray
    accuracy: np.ndarray
    league_usage: float
    league_accuracy: float


def swings_of(context: Context, player_ids: Sequence[int]) -> Swings | None:
    """What the context says of these players' swings, by place. A player it says nothing of has
    the league's. None where it has no league swing, as with C13 not built or before the league
    has a night: no night is swung then."""
    league_usage = context.number("C13", f"league_{USAGE_SWING}")
    league_accuracy = context.number("C13", f"league_{ACCURACY_SWING}")
    if league_usage is None or league_accuracy is None:
        return None
    own: dict[str, dict[int, float]] = {USAGE_SWING: {}, ACCURACY_SWING: {}}
    for value in context.of("C13"):
        if value.player_id is not None and value.number is not None and value.name in own:
            own[value.name][value.player_id] = value.number
    ids = tuple(int(player_id) for player_id in player_ids)
    return Swings(
        ids,
        np.array([own[USAGE_SWING].get(player_id, league_usage) for player_id in ids], dtype=float),
        np.array([own[ACCURACY_SWING].get(player_id, league_accuracy) for player_id in ids], dtype=float),
        league_usage,
        league_accuracy,
    )


def of_the_league(given: Swings) -> Swings:
    """The same with every player given the league's swings."""
    many = len(given.player_ids)
    return replace(
        given, usage=np.full(many, given.league_usage), accuracy=np.full(many, given.league_accuracy)
    )


def nights(given: Swings, normals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each player's night from two standard normal numbers: what his strength is multiplied by,
    and what is added to the log odds of his makes.

    ``normals`` ends in a row for each player and two columns, usage's and accuracy's, and may
    have any shape before that, such as one layer for each simulated game. Both answers have its
    shape without the last column.

    Raises ModelError if it hasn't a row for each player and two columns.
    """
    if normals.ndim < 2 or normals.shape[-2:] != (len(given.player_ids), 2):
        raise ModelError(
            f"nights was handed numbers of shape {normals.shape}. It takes a row for each of the "
            f"{len(given.player_ids)} players and two columns."
        )
    times: np.ndarray = np.exp(given.usage * normals[..., 0] - given.usage**2 / 2)
    shifts: np.ndarray = given.accuracy * normals[..., 1]
    return times, shifts


def on_the_night(laid: LaidOut, times: np.ndarray, shifts: np.ndarray) -> LaidOut:
    """The laid-out rates of one night: each player's strength multiplied by his number of
    ``times``, and his accuracy from every zone moved by his shift of the log odds.

    Raises ModelError if either hasn't one number for each player laid out.
    """
    many = len(laid.player_ids)
    if times.shape != (many,) or shifts.shape != (many,):
        raise ModelError(
            f"on_the_night was handed {times.shape} multipliers and {shifts.shape} shifts for {many} "
            "players. It takes one of each for each player, for one night."
        )
    return replace(laid, strength=laid.strength * times, accuracy=shifted(laid.accuracy, shifts[:, None]))
