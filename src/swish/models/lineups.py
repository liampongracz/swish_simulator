"""The five on offense: what the teammates beside a player do to his chance. The first part of
step 2.5 of the possession model.

The design is in the Possession model tab, under "How an adjustment is fitted" and "Lineup
effects". What was chosen here is in docs/decisions/2026-12-11-the-five-on-offense.md.

A player's rates were earned beside the teammates he usually plays with. Two numbers of the five
he is in tonight say how far it is from that:

- **the usage load** (F1): the sum of the five's usage strengths (C1), less the sum he usually
  plays in, which C1 gives as his ``usual_sum``. A five of average players sums to 1.
- **spacing** (F2): his four teammates' made threes for each attempt, added up, less what he
  usually has around him.

Each moves five things by a slope fitted across the league: the log odds that his attempt in the
half court is a three, that a two is at the rim, that a shot at the rim that draws no foul goes
in, that one from elsewhere does, and that a chance he ends is a turnover. Spacing has no part in
the last.

``lineups_of`` reads a context once and lays the numbers out by place, as
``swish.models.laid_out`` lays the rates out. ``shifts`` then gives, for many chances at once,
what is added to each of the five log odds, a column for each in the order of ``OUTCOMES``, and
the draws of ``swish.models.laid_out`` take it as their last argument.

**Creation** (F3) is a third number: his four teammates' assist rates, added up, less what he
usually has around him. It moves the log odds that a chance he ends is a turnover, and that a
shot he makes is assisted. ``created_of`` reads it, ``creation_shifts`` gives its part of the
turnover in the shape ``shifts`` has, to be added to it, and ``assisted_shift`` gives what
``swish.models.laid_out.assist`` takes as its last argument.

Nothing is moved where it can't be sized. A player with no usual sum or no usual spacing, as one
who hasn't played this season, has no shift from it. A teammate the context says nothing of has
an average player's strength and the league's spacing. A context built without F1 or F2 has no
slope for it, and every shift from it is 0.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.features.lineups import (
    ASSISTED,
    OUTCOMES,
    TURNOVER,
    creation_effect_on,
    load_effect_on,
    spacing_effect_on,
)
from swish.features.offense import EVEN
from swish.features.shares import LINEUP_WEIGHT
from swish.models.errors import ModelError

__all__ = [
    "Created",
    "Lineups",
    "apart",
    "assisted_shift",
    "created_of",
    "creation_apart",
    "creation_shifts",
    "lineups_of",
    "load_alone",
    "shifts",
    "spacing_alone",
]


@dataclass(frozen=True)
class Lineups:
    """What the five on offense move a chance by, for some players, by place. Each of the first
    four arrays has a number for each of ``player_ids``, in their order.

    ``strength`` is each player's usage strength and ``usual_load`` the sum of the five he usually
    plays in. ``spacing`` is the threes he makes for each field goal attempt, and
    ``usual_spacing`` what his four teammates' usually add up to. A usual the context hasn't is
    not a number.

    ``load`` and ``room`` are how far each log odds moves for each 1 the load and the spacing are
    above his usual, in the order of ``OUTCOMES``, with each feature's weight already in.
    """

    player_ids: tuple[int, ...]
    strength: np.ndarray
    usual_load: np.ndarray
    spacing: np.ndarray
    usual_spacing: np.ndarray
    load: np.ndarray
    room: np.ndarray


def _by_player(context: Context, feature: str, name: str) -> dict[int, float]:
    return {
        value.player_id: value.number
        for value in context.of(feature)
        if value.name == name and value.player_id is not None and value.number is not None
    }


def _slopes(context: Context, feature: str, name_of: Callable[[str], str]) -> np.ndarray:
    weight = context.number(feature, LINEUP_WEIGHT) or 0.0
    return np.array([weight * (context.number(feature, name_of(outcome)) or 0.0) for outcome in OUTCOMES])


def lineups_of(context: Context, player_ids: Sequence[int]) -> Lineups:
    """What the context says of these players and of the slopes, by place. A context without F1
    or F2 gives slopes of 0 for it."""
    ids = tuple(int(player_id) for player_id in player_ids)
    strength, usual = _by_player(context, "C1", "strength"), _by_player(context, "C1", "usual_sum")
    room, around = _by_player(context, "F2", "spacing"), _by_player(context, "F2", "usual_spacing")
    league = context.number("F2", "league_spacing")
    slopes = _slopes(context, "F2", spacing_effect_on)
    return Lineups(
        ids,
        np.array([strength.get(player_id, EVEN) for player_id in ids], dtype=float),
        np.array([usual.get(player_id, np.nan) for player_id in ids], dtype=float),
        np.array([room.get(player_id, league or 0.0) for player_id in ids], dtype=float),
        np.array([around.get(player_id, np.nan) for player_id in ids], dtype=float),
        _slopes(context, "F1", load_effect_on),
        # Without the league's spacing there is nothing to give a teammate the context hasn't.
        slopes if league is not None else np.zeros(len(OUTCOMES)),
    )


def load_alone(given: Lineups) -> Lineups:
    """The same with spacing moving nothing."""
    return replace(given, room=np.zeros(len(OUTCOMES)))


def spacing_alone(given: Lineups) -> Lineups:
    """The same with the usage load moving nothing."""
    return replace(given, load=np.zeros(len(OUTCOMES)))


def apart(given: Lineups, shooter: np.ndarray, five: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """How far each chance's five is from what its player usually has: the usage load and the
    spacing around him, each less his usual, and 0 where he has no usual.

    ``shooter`` has the place of the player with the ball for each of n chances and ``five`` the
    places of the five on offense, n by 5, the player among them.

    Raises ModelError if a chance's player isn't one of its five.
    """
    shooter, five = np.asarray(shooter), np.asarray(five)
    if five.ndim != 2 or five.shape != (len(shooter), 5) or not (five == shooter[:, None]).any(axis=1).all():
        raise ModelError(
            f"apart was handed fives of shape {five.shape} for {len(shooter)} chances. It takes five "
            "places for each chance, the player with the ball among them."
        )
    load = given.strength[five].sum(axis=1) - given.usual_load[shooter]
    room = given.spacing[five].sum(axis=1) - given.spacing[shooter] - given.usual_spacing[shooter]
    return np.nan_to_num(load), np.nan_to_num(room)


def shifts(given: Lineups, shooter: np.ndarray, five: np.ndarray) -> np.ndarray:
    """What the five on offense add to each of a chance's log odds: n by 5, in the order of
    ``OUTCOMES``. ``shooter`` and ``five`` are as ``apart`` takes them."""
    load, room = apart(given, shooter, five)
    moved: np.ndarray = load[:, None] * given.load + room[:, None] * given.room
    return moved


# Creation (F3): the passing around a player.


@dataclass(frozen=True)
class Created:
    """What the passing around a player moves, for some players, by place. ``creation`` is each
    player's assist rate and ``usual_creation`` what his four teammates' usually add up to, which
    is not a number where the context hasn't it. ``turnover`` and ``assisted`` are how far the log
    odds of each move for each 1 the creation around him is above his usual, with the feature's
    weight already in."""

    player_ids: tuple[int, ...]
    creation: np.ndarray
    usual_creation: np.ndarray
    turnover: float
    assisted: float


def created_of(context: Context, player_ids: Sequence[int]) -> Created:
    """What the context says of these players' passing and of creation's slopes, by place. A
    context without F3, or one with no league rate to give a teammate it hasn't, gives slopes of
    0."""
    ids = tuple(int(player_id) for player_id in player_ids)
    passing, around = _by_player(context, "F3", "creation"), _by_player(context, "F3", "usual_creation")
    league = context.number("F3", "league_creation")
    weight = (context.number("F3", LINEUP_WEIGHT) or 0.0) if league is not None else 0.0
    return Created(
        ids,
        np.array([passing.get(player_id, league or 0.0) for player_id in ids], dtype=float),
        np.array([around.get(player_id, np.nan) for player_id in ids], dtype=float),
        weight * (context.number("F3", creation_effect_on(TURNOVER)) or 0.0),
        weight * (context.number("F3", creation_effect_on(ASSISTED)) or 0.0),
    )


def creation_apart(given: Created, shooter: np.ndarray, five: np.ndarray) -> np.ndarray:
    """How far the passing around each chance's player is from what he usually has: his four
    teammates' assist rates added up, less his usual, and 0 where he has no usual. ``shooter``
    and ``five`` are as ``apart`` takes them.

    Raises ModelError if a chance's player isn't one of its five.
    """
    shooter, five = np.asarray(shooter), np.asarray(five)
    if five.ndim != 2 or five.shape != (len(shooter), 5) or not (five == shooter[:, None]).any(axis=1).all():
        raise ModelError(
            f"creation_apart was handed fives of shape {five.shape} for {len(shooter)} chances. It takes "
            "five places for each chance, the player with the ball among them."
        )
    around = given.creation[five].sum(axis=1) - given.creation[shooter] - given.usual_creation[shooter]
    far: np.ndarray = np.nan_to_num(around)
    return far


def creation_shifts(given: Created, shooter: np.ndarray, five: np.ndarray) -> np.ndarray:
    """What the passing around a player adds to each of a chance's log odds: n by 5, in the order
    of ``OUTCOMES``, with a number for the turnover alone. It is added to what ``shifts`` gives
    and handed to the draws with it."""
    moved = np.zeros((len(np.asarray(shooter)), len(OUTCOMES)))
    moved[:, OUTCOMES.index(TURNOVER)] = given.turnover * creation_apart(given, shooter, five)
    return moved


def assisted_shift(given: Created, shooter: np.ndarray, five: np.ndarray) -> np.ndarray:
    """What the passing around a shooter adds to the log odds that his make is assisted, for each
    of n makes. ``swish.models.laid_out.assist`` takes it as its last argument."""
    moved: np.ndarray = given.assisted * creation_apart(given, shooter, five)
    return moved
