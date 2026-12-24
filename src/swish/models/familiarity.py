"""How long the five on offense have played together: step 3.4 of the possession model, the candidate F7.

The design is in the Possession model tab, under "Lineup effects" and "Build steps and tests". What was
chosen here is in docs/decisions/2026-12-22-the-stage-3-candidates.md.

A five has two numbers, as ``swish.features.familiarity`` works them out: the average over its ten pairs
of the log of 1 plus the possessions each has played together this season, and the log of 1 plus its
own. Each, less what the player with the ball usually has around him, moves the five things the usage
load and spacing move by a slope fitted across the league.

``familiar_of`` reads a context once and lays the counts out by place: the fives as sorted numbers to be
searched, one for each five of places, and the pairs as a square. ``shifts`` then gives, for many chances
at once, what is added to each of the five log odds, a column for each in the order of ``OUTCOMES``, to
be added to what ``swish.models.lineups.shifts`` gives. A player with no usual, as one who hasn't played
this season, has no shift, and with no slope in the context every shift is 0.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.familiarity import Familiarity, five_effect_on, pairs_effect_on
from swish.features.lineups import OUTCOMES

__all__ = ["Familiar", "apart", "familiar_of", "shifts", "together"]

_FIRST, _SECOND = np.triu_indices(5, 1)


@dataclass(frozen=True)
class Familiar:
    """How long some players have played together, by place in ``player_ids``.

    ``codes`` has a number for each five that has, from the lowest up, and ``fives`` the possessions of
    each, in the same order. ``pairs`` has a row and a column for each player: the log of 1 plus the
    possessions the two have played together. ``usual_five`` and ``usual_pairs`` are what each player
    usually has around him, not a number where it isn't known. ``by_five`` and ``by_pairs`` are how
    far each of ``OUTCOMES``' log odds moves for each 1 above it.
    """

    player_ids: tuple[int, ...]
    codes: np.ndarray
    fives: np.ndarray
    pairs: np.ndarray
    usual_five: np.ndarray
    usual_pairs: np.ndarray
    by_five: np.ndarray
    by_pairs: np.ndarray


def _codes(five: np.ndarray, players: int) -> np.ndarray:
    """One number for each five of places, whatever order it comes in: n of them from n by 5."""
    found: np.ndarray = np.sort(five, axis=1) @ (players ** np.arange(5, dtype=np.int64))
    return found


def familiar_of(context: Context, player_ids: Sequence[int]) -> Familiar | None:
    """What a context says of how long these players have played together (F7), and what it does to a
    chance. None where it has no slope. Before anybody has played together every count is none."""
    if not any(context.number("F7", pairs_effect_on(outcome)) is not None for outcome in OUTCOMES):
        return None
    ids = tuple(int(player_id) for player_id in player_ids)
    place = {player_id: at for at, player_id in enumerate(ids) if player_id}
    table = context.table("F7", Familiarity)
    pairs = np.zeros((len(ids), len(ids)))
    fives: list[tuple[int, ...]] = []
    counts: list[int] = []
    if table is not None:
        for (_, one, other), possessions in table.pairs.items():
            if one in place and other in place:
                pairs[place[one], place[other]] = pairs[place[other], place[one]] = np.log1p(possessions)
        for (_, *five), possessions in table.fives.items():
            if all(one in place for one in five):
                fives.append(tuple(place[one] for one in five))
                counts.append(possessions)
    codes = _codes(np.array(fives, dtype=np.int64).reshape(len(fives), 5), len(ids))
    order = np.argsort(codes)

    def usual(name: str) -> np.ndarray:
        given = {
            value.player_id: value.number
            for value in context.of("F7")
            if value.name == name and value.number is not None
        }
        return np.array([given.get(one, np.nan) for one in ids], dtype=float)

    def slopes(name_of: Callable[[str], str]) -> np.ndarray:
        return np.array([context.number("F7", name_of(outcome)) or 0.0 for outcome in OUTCOMES])

    return Familiar(
        ids,
        codes[order],
        np.array(counts, dtype=float)[order],
        pairs,
        usual("usual_five"),
        usual("usual_pairs"),
        slopes(five_effect_on),
        slopes(pairs_effect_on),
    )


def together(given: Familiar, five: np.ndarray) -> np.ndarray:
    """The possessions each five of places, n by 5, had played together before tonight."""
    if not given.codes.size:
        return np.zeros(len(five))
    codes = _codes(five, len(given.player_ids))
    at = np.minimum(np.searchsorted(given.codes, codes), given.codes.size - 1)
    found: np.ndarray = np.where(given.codes[at] == codes, given.fives[at], 0.0)
    return found


def apart(given: Familiar, shooter: np.ndarray, five: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """How far the familiarity of each five, and of its pairs, is above what the player with the ball
    usually has around him: 0 where he has no usual."""
    of_five = np.log1p(together(given, five)) - given.usual_five[shooter]
    of_pairs = given.pairs[five[:, _FIRST], five[:, _SECOND]].mean(axis=1) - given.usual_pairs[shooter]
    return np.nan_to_num(of_five, nan=0.0), np.nan_to_num(of_pairs, nan=0.0)


def shifts(given: Familiar, shooter: np.ndarray, five: np.ndarray) -> np.ndarray:
    """What the five's time together adds to the log odds of each of ``OUTCOMES``: n by 5, to be added
    to what the five on offense do otherwise."""
    of_five, of_pairs = apart(given, shooter, five)
    found: np.ndarray = of_five[:, None] * given.by_five + of_pairs[:, None] * given.by_pairs
    return found
