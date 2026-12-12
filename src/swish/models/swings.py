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

**The second layer, the uncertainty of a rate,** is here too, for the same two rates. A strength
or an accuracy is an estimate from a sample, and the design has each player's true rates "drawn
once for each simulated game" from "the estimate's effective sample size, so thin samples give
wide ranges". ``unsure_of`` reads how unsure each is from the sample beside its value: a rate
counted from n events is unsure in its log by about one over the root of n, and a chance p counted
from n tries in its log odds by one over the root of n times p times (1 - p). ``true_rates`` turns
one standard normal number for the strength and one for each zone into a multiplier and a shift
for each zone, which ``on_the_night`` takes as it takes a night's. The two layers are drawn apart
and both applied: the multipliers multiply and the shifts add.

A swing of s widens a count whose binomial spread is v by about s squared times v squared, which
is how C13 is measured and how ``swish.backtest.swings`` scores both layers.

The shift of the log odds moves the average accuracy by a hair, since a chance isn't a straight
line in its log odds: under a thousandth for the swings the league has.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.features.offense import ZONES, accuracy_of
from swish.features.swings import ACCURACY_SWING, USAGE_SWING
from swish.models.errors import ModelError
from swish.models.laid_out import LaidOut, shifted

__all__ = [
    "Swings",
    "Unsure",
    "nights",
    "of_the_league",
    "on_the_night",
    "swings_of",
    "true_rates",
    "unsure_of",
]

# No rate is taken to be more unsure than this, in its log or its log odds: a sample of next to
# nothing would otherwise give a night of nonsense.
MOST_UNSURE = 1.0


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
    ``times``, and his accuracy moved by his shift of the log odds. ``shifts`` has one number for
    each player, for every zone alike, or a row for each player with one for each zone.

    Raises ModelError if either hasn't its numbers for each player laid out.
    """
    many = len(laid.player_ids)
    if times.shape != (many,) or shifts.shape not in ((many,), (many, len(ZONES))):
        raise ModelError(
            f"on_the_night was handed {times.shape} multipliers and {shifts.shape} shifts for {many} "
            "players. It takes one of each for each player, or a shift for each zone, for one night."
        )
    by_zone = shifts[:, None] if shifts.ndim == 1 else shifts
    return replace(laid, strength=laid.strength * times, accuracy=shifted(laid.accuracy, by_zone))


@dataclass(frozen=True)
class Unsure:
    """How unsure some players' rates are, by place, each as a standard deviation: ``usage`` of
    the log of each player's strength, and ``accuracy``, a row for each player, of the log odds of
    his make from each zone in the order of ``ZONES``."""

    player_ids: tuple[int, ...]
    usage: np.ndarray
    accuracy: np.ndarray


def unsure_of(context: Context, player_ids: Sequence[int]) -> Unsure:
    """How unsure the context's strengths (C1) and accuracies (C3) are for these players, by
    place, from the sample beside each value. A rate with no sample, as a player's the context
    says nothing of, is taken as sure: there is nothing to size its range from."""
    usage: dict[int, float] = {}
    accuracy: dict[tuple[int, str], float] = {}
    for value in context.of("C1"):
        if value.player_id is not None and value.name == "strength" and value.number and value.sample:
            usage[value.player_id] = (value.sample * value.number) ** -0.5
    names = {accuracy_of(zone): zone for zone in ZONES}
    for value in context.of("C3"):
        if value.player_id is None or value.name not in names or value.number is None or not value.sample:
            continue
        behind = value.sample * value.number * (1.0 - value.number)
        if behind > 0:
            accuracy[value.player_id, names[value.name]] = behind**-0.5
    ids = tuple(int(player_id) for player_id in player_ids)
    return Unsure(
        ids,
        np.minimum([usage.get(player_id, 0.0) for player_id in ids], MOST_UNSURE),
        np.minimum(
            np.array([[accuracy.get((player_id, zone), 0.0) for zone in ZONES] for player_id in ids]).reshape(
                len(ids), len(ZONES)
            ),
            MOST_UNSURE,
        ),
    )


def true_rates(unsure: Unsure, normals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each player's true rates for one simulated game, from standard normal numbers: what his
    strength is multiplied by, whose average is 1, and what is added to the log odds of his make
    from each zone.

    ``normals`` ends in a row for each player and a column for the strength and then one for each
    zone, and may have any shape before that. The multipliers have its shape without the columns,
    and the shifts have a column for each zone.

    Raises ModelError if it hasn't a row for each player and those columns.
    """
    columns = 1 + len(ZONES)
    if normals.ndim < 2 or normals.shape[-2:] != (len(unsure.player_ids), columns):
        raise ModelError(
            f"true_rates was handed numbers of shape {normals.shape}. It takes a row for each of the "
            f"{len(unsure.player_ids)} players and {columns} columns."
        )
    times: np.ndarray = np.exp(unsure.usage * normals[..., 0] - unsure.usage**2 / 2)
    shifts: np.ndarray = unsure.accuracy * normals[..., 1:]
    return times, shifts
