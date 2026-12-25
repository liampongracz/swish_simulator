"""The fourth quarter's points in simulated games against the real one's.

Stage 3's gate asks for better "fourth-quarter scoring in close games" (the Backtest and scoring
tab, under "Stage sign-off"). A game's fourth quarter is scored on the points both teams score in it,
overtime left out, by the absolute miss of the simulated average and by CRPS, a new version of the
simulator against the one before it on the same games. It is scored on three sets of games:

- ``CLOSE``, what the gate holds: the games no more than ``CLOSE_AFTER_THREE`` points apart after
  the third quarter. What a close fourth quarter is like depends on its being close, so each version is
  scored on those of its simulated games that were as close after three quarters, and not on them
  all.
- ``EVEN``: the games stage 1 had no more than ``EVEN_BEFORE`` points apart before the tip, each
  version scored on every simulated game. Nothing of the game itself picks these, so they are the
  check on the first set.
- ``EVERY_GAME``: every game, on every simulated game, for how high or low the fourth quarters run.

Each set also keeps the averages and where the real points fell among the simulated, for the bias and
the share inside the middle 50 and 80 percent. What was chosen is in
docs/decisions/2026-12-22-the-stage-3-gate.md.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from swish.backtest.draws import Draw
from swish.backtest.scoring import Compared, crps, in_middle, placed
from swish.simulator.output import Simulations

__all__ = [
    "CLOSE",
    "CLOSE_AFTER_THREE",
    "EVEN",
    "EVEN_BEFORE",
    "EVERY_GAME",
    "SETS",
    "Fourth",
    "FourthScored",
    "Fourths",
    "add_fourth",
    "fourth_of",
    "fourths_scored",
    "join_fourths",
    "simulated_fourth",
]

# The three sets of games.
CLOSE, EVEN, EVERY_GAME = "close", "even", "every"
SETS = (CLOSE, EVEN, EVERY_GAME)
# How many points apart two teams may be after the third quarter for the fourth to be a close game's,
# and how many apart stage 1 may have them before the tip: the plan of step 4, 2026-12-21.
CLOSE_AFTER_THREE = 8
EVEN_BEFORE = 6.0
# The fewest simulated games a version may be scored on.
LEAST_GAMES = 10
_QUARTERS = 4


@dataclass(frozen=True)
class Fourth:
    """One real game's fourth quarter: the home team's margin after the third, the points both teams
    scored in the fourth, stage 1's margin before the tip where it has one, and a number from 0 to 1
    drawn for the game, which places the real points within a step of the simulated ones alike under
    every version."""

    after_three: float
    points: float
    before: float | None
    uniform: float = 0.5


@dataclass
class FourthSet:
    """One set's games scored: each date's absolute misses and CRPS under the new version
    (``players``) and the old (``league``), and for each game the real points, the two versions'
    averages, and where the real points fell among each version's simulated ones."""

    miss: Draw = field(default_factory=Draw)
    ranged: Draw = field(default_factory=Draw)
    games: list[tuple[float, float, float, float, float]] = field(default_factory=list)


@dataclass
class Fourths:
    """Every set's games. ``left_out`` counts, by set, the games one version had fewer than
    ``LEAST_GAMES`` simulated games of."""

    sets: dict[str, FourthSet] = field(default_factory=lambda: {name: FourthSet() for name in SETS})
    left_out: Counter[str] = field(default_factory=Counter)


def fourth_of(
    periods: dict[bool, Sequence[int]], before: float | None, uniform: float = 0.5
) -> Fourth | None:
    """A real game's fourth quarter from each team's points by period, the home team's under True.
    None where either team's aren't known through the fourth."""
    if set(periods) != {True, False} or any(len(points) < _QUARTERS for points in periods.values()):
        return None
    home, away = periods[True], periods[False]
    third = _QUARTERS - 1
    return Fourth(
        float(sum(home[:third]) - sum(away[:third])), float(home[third] + away[third]), before, uniform
    )


def simulated_fourth(sims: Simulations) -> tuple[np.ndarray, np.ndarray] | None:
    """By simulated game, the home team's margin after the third quarter and the points both teams
    scored in the fourth. None at stage 1, which plays no quarter."""
    if sims.periods is None:
        return None
    periods = sims.periods.astype(np.int64)
    after = periods[:, :, : _QUARTERS - 1].sum(axis=2)
    return after[:, 0] - after[:, 1], periods[:, :, _QUARTERS - 1].sum(axis=1)


def add_fourth(fourths: Fourths, day: date, new: Simulations, old: Simulations, real: Fourth) -> None:
    """Add one game, the new version's simulated games against the old one's, to each set it is in."""
    mine, theirs = simulated_fourth(new), simulated_fourth(old)
    if mine is None or theirs is None:
        return
    within = {
        CLOSE: abs(real.after_three) <= CLOSE_AFTER_THREE,
        EVEN: real.before is not None and abs(real.before) <= EVEN_BEFORE,
        EVERY_GAME: True,
    }
    for name, is_in in within.items():
        if not is_in:
            continue
        drawn = [
            points[np.abs(after) <= CLOSE_AFTER_THREE] if name == CLOSE else points
            for after, points in (mine, theirs)
        ]
        if min(len(one) for one in drawn) < LEAST_GAMES:
            fourths.left_out[name] += 1
            continue
        means = [float(one.mean()) for one in drawn]
        kept = fourths.sets[name]
        kept.miss.add_losses(day, abs(means[0] - real.points), abs(means[1] - real.points))
        kept.ranged.add_losses(day, crps(drawn[0], real.points), crps(drawn[1], real.points))
        at = [placed(real.points, one, real.uniform) for one in drawn]
        kept.games.append((real.points, means[0], means[1], at[0], at[1]))


def join_fourths(whole: Fourths, part: Fourths) -> None:
    """Add the games of ``part``, walked on other dates, to those of ``whole``."""
    for name, more in part.sets.items():
        kept = whole.sets[name]
        kept.miss.join(more.miss)
        kept.ranged.join(more.ranged)
        kept.games.extend(more.games)
    whole.left_out.update(part.left_out)


@dataclass(frozen=True)
class FourthScored:
    """One set scored: how many games, the absolute miss and the CRPS of the new version against the
    old, the real points on average beside each version's, and the share of the real points inside the
    middle 50 and 80 percent of each version's simulated ones."""

    games: int
    miss: Compared
    ranged: Compared
    real: float
    new: float
    old: float
    new_inside: tuple[float, float]
    old_inside: tuple[float, float]


def fourths_scored(fourths: Fourths) -> dict[str, FourthScored]:
    """Each set that has a game, scored."""
    found = {}
    for name, kept in fourths.sets.items():
        miss, ranged = kept.miss.compared(), kept.ranged.compared()
        if miss is None or ranged is None:
            continue
        real, new, old, _, _ = (float(one) for one in np.mean(kept.games, axis=0))
        inside = [
            np.mean([in_middle(game[version]) for game in kept.games], axis=0).astype(float)
            for version in (3, 4)
        ]
        found[name] = FourthScored(
            len(kept.games),
            miss,
            ranged,
            real,
            new,
            old,
            (float(inside[0][0]), float(inside[0][1])),
            (float(inside[1][0]), float(inside[1][1])),
        )
    return found
