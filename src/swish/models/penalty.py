"""The penalty: how a defense fouls, and what its fouls give, by where it stands toward it. Step 3.2 of
the possession model.

The design is in the Possession model tab, and in the Features tab, row H3. What the feature gives is
in docs/decisions/2026-12-15-the-penalty.md, and how it is used here in
docs/decisions/2026-12-22-the-penalty-and-the-late-game.md.

The penalty is a rule, and the simulator keeps each simulated period's team fouls to apply it. A
defense's standing is how many fouls it can commit before the next gives free throws:

- ``to_give``: that number, from its fouls toward the penalty in the period and those of them in the
  last two minutes. It is ``swish.features.penalty.to_give`` for many chances at once.

What the league does at each standing (H3's table) moves the fouls that aren't on a shot, which
``swish.models.other_fouls`` draws:

- ``more_fouls``: what is added to the log odds that a chance has one. The players' rates (C6, D7) are
  over every chance, in and out of the penalty alike, so it is the standing's rate over that.
- ``to_the_line``: given such a foul, the chance that it sends the offense to the line, in place of the
  one share stage 2 has for every foul: nearly always in the penalty, and next to never out of it.

**In the last two minutes** the league's rates hold its fouls on purpose, whatever the score and
whichever the period, since the table pools both. Where those fouls are drawn by themselves
(``swish.models.late_game``) a chance in the last two minutes of the fourth quarter or an overtime
reads the rates of the rest of a period, in the penalty or out of it, so that no such foul is counted
twice. One in the last two minutes of the first three quarters reads the league's of those minutes
alone, where there are none. ``apart`` says so.

**By the clock.** A defense fouls less in the first minutes of a game than in any after, whatever its
standing. ``more_fouls`` has it with the standing's, but in a period's last two minutes, whose rates are
their own; ``more_shooting`` is the same for the shooting fouls, which ``swish.models.laid_out`` draws and
the standing doesn't move.
"""

from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.penalty import OVERTIME, STRETCHES, Penalty, PenaltyCell
from swish.features.queries import STRETCH_SECONDS

__all__ = [
    "MOST_TO_GIVE",
    "Standings",
    "more_fouls",
    "more_shooting",
    "standings_of",
    "stretch_of",
    "to_give",
    "to_the_line",
]

# The most fouls a defense can have to give: a quarter with none yet.
MOST_TO_GIVE = 4
_QUARTERS = 4
# A standing's share of fouls that send the offense to the line is pulled toward the share of every
# standing on its side of the penalty by this many fouls, as some have only a few.
_FOULS = 50.0


@dataclass(frozen=True)
class Standings:
    """``Penalty`` laid out as the draws read it. ``moved`` is what is added to the log odds of a foul
    not on a shot and ``line`` the share of such fouls that end at the line, both by whether the
    period is an overtime, whether it is in its last two minutes and the fouls to give. ``apart_moved``
    and ``apart_line`` are the same for the last two minutes with the fouls on purpose drawn by
    themselves: those of the rest of every period, and those of the first three quarters' last two
    minutes, by whether the defense has a foul to give. ``by_clock`` is what the clock adds to the log
    odds of a shooting foul on a try and of a foul not on a shot, by the period, the last being an
    overtime, and the stretch of it. The rest is the rule."""

    moved: np.ndarray
    line: np.ndarray
    apart_moved: np.ndarray
    apart_line: np.ndarray
    quarter_fouls: int
    overtime_fouls: int
    late_seconds: float
    late_fouls: int
    by_clock: np.ndarray


def _shift(relative: float) -> float:
    """A rate over the league's, as what is added to the log odds. The rates are small enough for the
    odds to be the rate."""
    return float(np.log(relative)) if relative > 0 else 0.0


def _laid_out(table: Penalty) -> Standings:
    pooled = {True: table.in_penalty, False: table.out_of_penalty}

    def line(cell: PenaltyCell, side: PenaltyCell) -> float:
        return (cell.line_share * cell.fouls + _FOULS * side.line_share) / (cell.fouls + _FOULS)

    moved = np.empty((2, 2, MOST_TO_GIVE + 1))
    lined = np.empty_like(moved)
    for place in np.ndindex(moved.shape):
        is_overtime, is_late, give = bool(place[0]), bool(place[1]), int(place[2])
        side = pooled[give == 0]
        cell = table.cells.get((is_overtime, is_late, give), side)
        moved[place], lined[place] = _shift(cell.relative), line(cell, side)
    apart_moved, apart_line = np.empty((2, 2)), np.empty((2, 2))
    for free in (False, True):
        # The rest of every period, weighing each standing by its chances.
        early = [
            cell for (_, is_late, give), cell in table.cells.items() if not is_late and (give > 0) is free
        ]
        chances, fouls = sum(cell.chances for cell in early), sum(cell.fouls for cell in early)
        side = pooled[not free]
        rate = sum(cell.rate * cell.chances for cell in early) / chances if chances else side.rate
        apart_moved[0, int(free)] = _shift(rate / table.overall if table.overall > 0 else 1.0)
        share = sum(cell.line_share * cell.fouls for cell in early)
        apart_line[0, int(free)] = (share + _FOULS * side.line_share) / (fouls + _FOULS)
        # A defense has one foul to give at most in a last two minutes.
        ending = table.quarter_ends.get(table.late_fouls if free else 0, side)
        apart_moved[1, int(free)], apart_line[1, int(free)] = _shift(ending.relative), line(ending, side)
    by_clock = np.zeros((2, OVERTIME, STRETCHES))
    for (period, stretch), found in table.by_clock.items():
        by_clock[:, period - 1, stretch] = found.more_shooting, found.more_others
    return Standings(
        moved, lined, apart_moved, apart_line, table.quarter_fouls, table.overtime_fouls,
        float(table.late_seconds), table.late_fouls, by_clock,
    )  # fmt: skip


def standings_of(context: Context) -> Standings | None:
    """What a context has of the penalty, laid out once for it. None where it has none: one built for
    an earlier stage, or for a game before the league has played one."""

    def read() -> Standings | None:
        table = context.table("H3", Penalty)
        return None if table is None else _laid_out(table)

    return context.once("the penalty", read)


def to_give(
    given: Standings, period: int, left: np.ndarray, fouls: np.ndarray, late: np.ndarray
) -> np.ndarray:
    """How many fouls each defense can commit before the next gives free throws, with ``left`` seconds
    left in ``period``, from its fouls toward the penalty in the period and those of them in its last
    two minutes."""
    limit = given.overtime_fouls if period > _QUARTERS else given.quarter_fouls
    give = np.maximum(limit - fouls, 0)
    found: np.ndarray = np.where(
        left <= given.late_seconds, np.minimum(give, np.maximum(given.late_fouls - late, 0)), give
    )
    return found


def _read(
    by_standing: np.ndarray,
    outside: np.ndarray,
    period: int,
    late: np.ndarray,
    give: np.ndarray,
    apart: bool,
) -> np.ndarray:
    found: np.ndarray = by_standing[int(period > _QUARTERS), late.astype(int), give]
    if not apart:
        return found
    others: np.ndarray = np.where(late, outside[int(period < _QUARTERS), (give > 0).astype(int)], found)
    return others


def more_fouls(
    given: Standings, period: int, left: np.ndarray, give: np.ndarray, apart: bool = False
) -> np.ndarray:
    """What is added to the log odds that each chance of ``period`` has a foul not on a shot, from the
    seconds left in it and the fouls its defense has to give. ``apart`` says that fouls on purpose are drawn
    by themselves."""
    late = left <= given.late_seconds
    by_standing = _read(given.moved, given.apart_moved, period, late, give, apart)
    return by_standing + np.where(late, 0.0, _by_the_clock(given.by_clock[1], period, left))


def stretch_of(period: int, left: np.ndarray) -> np.ndarray:
    """Which stretch of ``period`` each chance began in, with ``left`` seconds left in it: which four
    minutes of a quarter, from 0, and 0 for the whole of an overtime."""
    if period > _QUARTERS:
        return np.zeros(np.shape(left), dtype=np.intp)
    gone = (STRETCHES * STRETCH_SECONDS - np.asarray(left, dtype=float)) // STRETCH_SECONDS
    return np.clip(gone, 0, STRETCHES - 1).astype(np.intp)


def _by_the_clock(shifts: np.ndarray, period: int, left: np.ndarray) -> np.ndarray:
    found: np.ndarray = shifts[min(period, OVERTIME) - 1, stretch_of(period, left)]
    return found


def more_shooting(given: Standings, period: int, left: np.ndarray) -> np.ndarray:
    """What the clock adds to the log odds that a try in each chance of ``period`` draws a shooting foul,
    from the seconds left in it as the chance began."""
    return _by_the_clock(given.by_clock[0], period, left)


def to_the_line(
    given: Standings, period: int, left: np.ndarray, give: np.ndarray, apart: bool = False
) -> np.ndarray:
    """Given such a foul, the chance that it sends the offense to the line, by the same."""
    return _read(given.line, given.apart_line, period, left <= given.late_seconds, give, apart)
