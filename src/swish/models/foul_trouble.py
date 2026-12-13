"""Foul trouble and fouling out: what a foul does to a player's night. Step 2.1c of the minutes and
rotation model.

The design is in the Minutes and rotation tab, under "Part 5: game events". What was chosen here
is in docs/decisions/2026-12-11-foul-trouble.md.

The simulator draws each personal foul and charges it to a player (H4). When a player on the
floor is charged with one, it asks this module the chance that his coach sits him for it, from
which of his fouls it is and the step, and draws.

- **The chance** is the league's share of such fouls after which the player sat (E6), read
  against the share after a first foul at the same point of a period, which is how often a player
  sits there for any reason: the part of it that the foul itself explains. A first foul never
  benches a player, and a sixth puts him out, which is the simulator's to do.
- **A benched player** leaves at the next step and stays off until ``back`` says: the start of the
  next period, and in the fourth quarter ``late_minutes`` before the end. From then the template
  has him again where it would have. One benched inside those last minutes is done for the night.
- **His replacement**, and a fouled-out player's, is the first of his ``stand_ins`` who is in
  uniform, off the floor and free to play: the teammates in the order they have come on for him
  (B13), pulled toward how alike their positions are.
- **Caution.** A player who stays on the floor in foul trouble fouls less. ``caution`` is, by the
  fouls a player holds, what his strength at being charged with the next is multiplied by (E6's
  ``charged_holding``), so a foul the five commit goes to a teammate more often. 1 where the
  context says nothing.

Lengthening a benched player's later spells toward his budget, as the design has it, is still to
come: for now he plays what the template gives him once he is back.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from swish.features import Context
from swish.features.fouls import (
    FOULS_OUT,
    LATE_MINUTES,
    PERIOD_STEPS,
    PERIODS,
    FoulTrouble,
    charged_name,
)
from swish.features.fouls import cell_of as cell_of_foul
from swish.features.rotations import STEPS
from swish.models.rotation import STEPS_A_MINUTE, pairs_for

__all__ = [
    "FOULS_OUT",
    "Trouble",
    "by_step",
    "chance_of_sitting",
    "chances_of_sitting",
    "from_foul",
    "stand_ins",
    "trouble_of",
]


@dataclass(frozen=True)
class Trouble:
    """What a foul does, laid out for the simulator's loop. ``chances`` is by how many personal
    fouls the player has with this one, 0 to ``FOULS_OUT``, and the step it is called at: the
    chance that he is benched for it. ``back`` is, by the step a player is benched at, the step
    he may come back at, which is ``STEPS`` where he is done for the night. ``caution`` is, by how
    many fouls a player holds, 0 to ``FOULS_OUT``, what his strength at being charged with another
    is multiplied by."""

    chances: np.ndarray
    back: np.ndarray
    caution: np.ndarray = field(default_factory=lambda: np.ones(FOULS_OUT + 1))


def by_step(table: FoulTrouble, late_minutes: float) -> Trouble:
    """A table of E6 by step, each foul's share read against a first foul's at the same step."""
    chances = np.zeros((FOULS_OUT + 1, STEPS))
    for step in range(STEPS):
        _, period, band = cell_of_foul(1, step)
        usual = table.sat[0][period][band]
        for fouls in range(2, FOULS_OUT):
            share = table.sat[fouls - 1][period][band]
            chances[fouls, step] = max(share - usual, 0.0) / (1.0 - usual) if usual < 1.0 else 0.0
    late = STEPS - round(late_minutes * STEPS_A_MINUTE)
    back = np.empty(STEPS, dtype=np.int64)
    for step in range(STEPS):
        period = step // PERIOD_STEPS
        if period < PERIODS - 1:
            back[step] = (period + 1) * PERIOD_STEPS
        else:
            back[step] = late if step < late else STEPS
    return Trouble(chances, back)


def trouble_of(context: Context) -> Trouble | None:
    """What a foul does, as tonight's context has it. None where it has no table of E6, and then
    no player is benched for a foul short of his sixth."""
    table = context.table("E6", FoulTrouble)
    if table is None:
        return None
    late = context.number("E6", LATE_MINUTES)
    caution = np.ones(FOULS_OUT + 1)
    for held in range(FOULS_OUT):
        number = context.number("E6", charged_name(held))
        if number is not None:
            caution[held] = number
    whole = by_step(table, 0.0 if late is None else late)
    return Trouble(whole.chances, whole.back, caution)


def from_foul(trouble: Trouble, first: int) -> Trouble:
    """The same with no player sat for a foul before his ``first``: the earlier fouls' chances are
    0."""
    kept = np.arange(FOULS_OUT + 1)[:, None] >= first
    return Trouble(np.where(kept, trouble.chances, 0.0), trouble.back, trouble.caution)


def chances_of_sitting(trouble: Trouble, fouls: np.ndarray, step: int) -> np.ndarray:
    """The chance that each of many players is benched for a foul called at a step, from how many
    personal fouls each has with it."""
    return np.asarray(trouble.chances[np.clip(fouls, 0, FOULS_OUT), step])


def chance_of_sitting(trouble: Trouble, fouls: int, step: int) -> float:
    """The same for one player."""
    return float(trouble.chances[min(max(fouls, 0), FOULS_OUT), step])


def stand_ins(context: Context, team_id: int, player_ids: Sequence[int]) -> np.ndarray:
    """Who replaces each of a team's players when he is taken off: by the place of the player
    leaving in ``player_ids``, the places of the others, the likeliest to come on for him first,
    and his own place last. The simulator takes the first who is in uniform, off the floor and
    free to play."""
    pairs = pairs_for(context, team_id)
    places = range(len(player_ids))
    order = np.empty((len(player_ids), len(player_ids)), dtype=np.int64)
    for place in places:
        leaving = int(player_ids[place])
        others = sorted(
            (other for other in places if other != place),
            key=lambda other: (-pairs.takes(leaving, int(player_ids[other])), other),
        )
        order[place] = [*others, place]
    return order
