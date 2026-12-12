"""Emptying the bench: what a team does when the game is decided. Step 2.1b of the minutes and
rotation model.

The design is in the Minutes and rotation tab, under "Part 5: game events". What was chosen here
is in docs/decisions/2026-12-11-emptying-the-bench.md.

A team far ahead or far behind in the second half takes its **regulars** off and plays out the
game with the end of its bench. They don't return unless the margin closes. At each half-minute
step of a simulated game the simulator asks this module, for each team that still has its
regulars on, the chance that it takes them off now, from the margin and the time left (B9), and
draws. From that step the team plays its **bench five** in place of its template's five, until the
game ends or the margin falls under ``margin_closes``, where the template's five comes back and
the team can empty its bench again.

- A team's regulars tonight are the five in uniform with the most minutes by stage 1, and its
  bench five the five with the fewest of the rest. A team with fewer than ten in uniform keeps
  the regulars with the fewest minutes on to make five.
- ``stepped`` moves many simulated games a step on at once, and ``emptied_along`` gives the chance
  that the bench is emptied at each step of one path of the margin, with no draw.

Foul trouble, the closing five and overtime are steps 2.1c and 2.1d.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.rotations import (
    LEADING,
    MARGIN_CLOSES,
    ON_THE_FLOOR,
    STEP_SECONDS,
    STEPS,
    TRAILING,
    BenchEmptied,
    band_of,
)
from swish.models.rotation import Night, tonight

__all__ = [
    "Benching",
    "bench_five",
    "bench_of",
    "benching_of",
    "by_step",
    "chance_of_emptying",
    "chances_of_emptying",
    "emptied_along",
    "regulars_of",
    "stepped",
]

_SIDES = (LEADING, TRAILING)


@dataclass(frozen=True)
class Benching:
    """When a team empties its bench, laid out for the simulator's loop. ``chances`` is by the
    side (0 for a team leading, 1 for one trailing), the band of the margin and the step: the
    chance that a team with its regulars on takes them off at that step. ``margins`` are the
    bands' lower edges, the first of them the least margin a bench is emptied at. The regulars
    come back where the margin falls under ``margin_closes``."""

    chances: np.ndarray
    margins: np.ndarray
    margin_closes: float

    @property
    def least_margin(self) -> int:
        return int(self.margins[0])


def by_step(table: BenchEmptied, margin_closes: float) -> Benching:
    """A table of B9 by step: each step reads the band of its minutes left."""
    chances = np.zeros((len(_SIDES), len(table.margins), STEPS))
    for step in range(table.first_step, STEPS):
        time = band_of((STEPS - step) * STEP_SECONDS / 60, table.minutes_left)
        for side, name in enumerate(_SIDES):
            chances[side, :, step] = [row[time] for row in table.chances[name]]
    return Benching(chances, np.array(table.margins, dtype=np.int64), margin_closes)


def benching_of(context: Context) -> Benching | None:
    """When a team empties its bench, as tonight's context has it. None where it has no table of
    B9, and then no bench is emptied."""
    table = context.table("B9", BenchEmptied)
    if table is None:
        return None
    closes = context.number("B9", MARGIN_CLOSES)
    return by_step(table, float(table.least_margin) if closes is None else closes)


def chances_of_emptying(benching: Benching, margins: np.ndarray, step: int) -> np.ndarray:
    """The chance that each of many teams with its regulars on takes them off at a step, from
    each one's own margin as the step begins: above 0 where it leads. It is 0 under the least
    margin, and at every step of the first half."""
    apart = np.abs(margins)
    band = np.clip(np.searchsorted(benching.margins, apart, side="right") - 1, 0, None)
    side = (margins < 0).astype(np.int64)
    return np.where(apart >= benching.least_margin, benching.chances[side, band, step], 0.0)


def chance_of_emptying(benching: Benching, margin: int, step: int) -> float:
    """The same for one team."""
    return float(chances_of_emptying(benching, np.array([margin]), step)[0])


def stepped(
    benching: Benching, emptied: np.ndarray, margins: np.ndarray, step: int, draws: np.ndarray
) -> np.ndarray:
    """Whether each of many teams has its bench emptied at a step, from whether it had at the
    step before, its own margin as this step begins, and a draw between 0 and 1 for each.

    A team whose margin has fallen under ``margin_closes`` has its regulars back. Any other with
    its bench emptied keeps it so, and one with its regulars on takes them off where its draw is
    under its chance.
    """
    now = emptied | (draws < chances_of_emptying(benching, margins, step))
    return np.asarray(now & (np.abs(margins) >= benching.margin_closes))


def emptied_along(benching: Benching, margins: Sequence[int]) -> np.ndarray:
    """The chance that a team's bench is emptied at each step of a game whose margin is known:
    ``margins`` are the team's own as each step begins. No draw is made: it is what ``stepped``
    comes to over many games played along the same path."""
    chance = np.zeros(len(margins))
    emptied = 0.0
    for step, margin in enumerate(margins):
        if abs(margin) < benching.margin_closes:
            emptied = 0.0
        else:
            emptied += (1.0 - emptied) * chance_of_emptying(benching, margin, step)
        chance[step] = emptied
    return chance


def _by_minutes(night: Night) -> list[int]:
    return sorted(night.minutes, key=lambda player_id: (-night.minutes[player_id], player_id))


def regulars_of(night: Night) -> tuple[int, ...]:
    """A team's regulars tonight: the five in uniform with the most minutes by stage 1."""
    return tuple(sorted(_by_minutes(night)[:ON_THE_FLOOR]))


def bench_of(night: Night) -> tuple[int, ...]:
    """The five a team plays once its bench is emptied: those in uniform with the fewest minutes
    by stage 1 of the players who aren't regulars, and where they are fewer than five, the
    regulars with the fewest beside them."""
    order = _by_minutes(night)
    rest = order[ON_THE_FLOOR:][::-1]
    kept = order[:ON_THE_FLOOR][::-1]
    return tuple(sorted([*rest, *kept][:ON_THE_FLOOR]))


def bench_five(
    context: Context, team_id: int, player_ids: Sequence[int], in_uniform: Sequence[bool]
) -> np.ndarray:
    """The five a team plays once its bench is emptied, with some of its players in uniform: the
    place of each in ``player_ids``, as ``templates_for`` names the players of its fives.

    Raises RotationError where fewer than five are in uniform.
    """
    playing = {int(player_id): bool(is_in) for player_id, is_in in zip(player_ids, in_uniform, strict=True)}
    place_of = {int(player_id): place for place, player_id in enumerate(player_ids)}
    five = bench_of(tonight(context, team_id, playing))
    return np.array([place_of[player_id] for player_id in five], dtype=np.int64)
