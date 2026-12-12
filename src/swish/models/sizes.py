"""Rebounding size: what the two fives' combined rebounding and their heights add to the log odds
that a rebounded miss goes to the offense. Part of step 2.5 of the possession model.

The design is in the Possession model tab, under "Lineup effects": rebounding size (F5) is
computed from the five and enters the rebound draw. What was chosen is in
docs/decisions/2026-12-11-rebounding-size.md.

The rebound draw gives a miss to the offense by the ten players' own shares: the offense's
strengths over both sides'. F5 has three slopes on top of that, fitted across the league: one for
how far the log of the offense's combined strength is above the league's usual, one for the same
of the defense's, and one for each inch the offense's five is taller than the defense's.

- ``sizes_of`` reads a context once for some players and lays their heights out by place, as
  ``swish.models.laid_out`` lays the shares out.
- ``more_offensive`` gives what the three add to the log odds for many misses at once, from each
  side's combined strength and how much taller the offense is. ``laid_strengths`` and
  ``strengths`` give the combined strengths as the rebound draws have them, and ``taller`` the
  difference in height.

What ``more_offensive`` gives is added to what ``swish.models.crashing.more_offensive`` gives for
the two teams, and the sum is the last argument of ``swish.models.laid_out.rebound`` and
``swish.models.shares.rebound``.

Nothing is moved where it can't be sized. A context built without F5, or for a game before the
league has rebounded a miss, has slopes of 0. A player with no height on file has the league's.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.shares import LINEUP_WEIGHT
from swish.features.sizes import HEIGHT, SIZED, size_effect_of, usual_strength_of
from swish.features.tendencies import DEFENSE, OFFENSE
from swish.models.errors import ModelError
from swish.models.laid_out import LaidOut
from swish.models.shares import Shares

__all__ = ["Sizes", "laid_strengths", "more_offensive", "sizes_of", "strengths", "taller"]

# The two fives are never taken to move the log odds of an offensive rebound by more than this.
_MOST = 0.5


@dataclass(frozen=True)
class Sizes:
    """What rebounding size moves, for some players, by place. ``heights`` is each player's
    height in inches, the league's for one with none on file. ``usual_offense`` and
    ``usual_defense`` are the league's usual combined strength of a five on each side. ``offense``,
    ``defense`` and ``height`` are the three slopes, with the feature's weight already in."""

    player_ids: tuple[int, ...]
    heights: np.ndarray
    usual_offense: float
    usual_defense: float
    offense: float
    defense: float
    height: float


def sizes_of(context: Context, player_ids: Sequence[int]) -> Sizes:
    """What the context says of these players' heights and of the slopes of rebounding size, by
    place. A context without F5, or one with no usual strength to set a five against, gives
    slopes of 0."""
    ids = tuple(int(player_id) for player_id in player_ids)
    usual = [context.number("F5", usual_strength_of(side)) for side in (OFFENSE, DEFENSE)]
    league = context.number("F5", "league_height")
    sized = all(number is not None and number > 0 for number in usual)
    weight = (context.number("F5", LINEUP_WEIGHT) or 0.0) if sized else 0.0
    slopes = [weight * (context.number("F5", size_effect_of(name)) or 0.0) for name in SIZED]
    on_file = {
        value.player_id: value.number
        for value in context.of("F5")
        if value.name == HEIGHT and value.player_id is not None and value.number is not None
    }
    # Without the league's height a missing one can't be filled, so height moves nothing.
    if league is None:
        slopes[SIZED.index(HEIGHT)] = 0.0
    return Sizes(
        ids,
        np.array([on_file.get(player_id, league or 0.0) for player_id in ids], dtype=float),
        (usual[0] or 1.0) if sized else 1.0,
        (usual[1] or 1.0) if sized else 1.0,
        *slopes,
    )


def strengths(given: Shares, offense: Sequence[int], defense: Sequence[int]) -> tuple[float, float]:
    """The combined rebounding strength of the five on offense and of the five on defense, as
    ``swish.models.shares.rebound`` has them: the players' shares on their side and the share
    credited to the side as a team."""
    mine = sum(given.of(player_id).offensive for player_id in offense) + given.team_offensive
    theirs = sum(given.of(player_id).defensive for player_id in defense) + given.team_defensive
    return mine, theirs


def laid_strengths(laid: LaidOut, offense: np.ndarray, defense: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The same for many misses at once, as ``swish.models.laid_out.rebound`` has them: ``offense``
    and ``defense`` are n by 5 places."""
    mine: np.ndarray = laid.offensive[np.asarray(offense)].sum(axis=1) + laid.team_offensive
    theirs: np.ndarray = laid.defensive[np.asarray(defense)].sum(axis=1) + laid.team_defensive
    return mine, theirs


def taller(given: Sizes, offense: np.ndarray, defense: np.ndarray) -> np.ndarray:
    """How many inches taller the five on offense is than the five on defense, on average, for
    each of n misses. ``offense`` and ``defense`` are n by 5 places in ``given.player_ids``.

    Raises ModelError if either isn't five places for each miss.
    """
    offense, defense = np.asarray(offense), np.asarray(defense)
    if offense.ndim != 2 or offense.shape[1] != 5 or defense.shape != offense.shape:
        raise ModelError(
            f"taller was handed fives of shapes {offense.shape} and {defense.shape}. It takes five "
            "places on each side for each miss."
        )
    apart: np.ndarray = given.heights[offense].mean(axis=1) - given.heights[defense].mean(axis=1)
    return apart


def more_offensive(
    given: Sizes,
    mine: np.ndarray | float,
    theirs: np.ndarray | float,
    inches_taller: np.ndarray | float,
) -> np.ndarray:
    """What the two fives' sizes add to the log odds that a rebounded miss goes to the offense, on
    top of what the ten players' shares give, for each of n misses. ``mine`` and ``theirs`` are
    the combined strengths of the offense and of the defense, and ``inches_taller`` what
    ``taller`` gives. A miss with a side of no strength is moved by nothing."""
    mine, theirs = (
        np.atleast_1d(np.asarray(mine, dtype=float)),
        np.atleast_1d(np.asarray(theirs, dtype=float)),
    )
    sized = (mine > 0) & (theirs > 0)
    above = np.log(np.where(sized, mine, 1.0) / given.usual_offense)
    their_above = np.log(np.where(sized, theirs, 1.0) / given.usual_defense)
    moved = given.offense * above + given.defense * their_above + given.height * np.asarray(inches_taller)
    clipped: np.ndarray = np.where(sized, np.clip(moved, -_MOST, _MOST), 0.0)
    return clipped
