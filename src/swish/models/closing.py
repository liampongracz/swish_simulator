"""The closing five and overtime: who a team has on the floor at the end of a close game. Step 2.1d
of the minutes and rotation model.

The design is in the Minutes and rotation tab, under "Part 5: game events". What was chosen here
is in docs/decisions/2026-12-11-the-closing-five.md.

In a close finish the closing five come on and stay on. ``closing_for`` gives a team's closing
fives for one set of players in uniform, each with a weight, and the simulator draws one for each
game it plays, as it draws a template.

- **The fives**, where ``from_history`` is on, as it is since 2024-25, are those the team has
  closed its close finishes with (B8), each weighed by how often and how lately. A five with a
  player who isn't in uniform tonight has him replaced by the player in uniform, not already in
  it, with the largest closing share, and its weight is multiplied by ``member_out`` for each one
  replaced. Fives that come to the same five players are one. A team with no close finish closes
  with the five with the largest shares.
- **The five**, where ``from_history`` is off, is the five in uniform with the largest closing
  shares. On 2024-25 that one five kept its players on the floor for more of the late, close-game
  time than the fives drawn by how often, 78.2% against 71.7%, but the draw scored better on who
  was on the floor at every share held but the whole, and a simulator draws.
- **How much it holds.** Even the best five played a little over three quarters of that time: a
  coach still makes changes late, for offense and defense, fouls and rest. A team closes with its
  closing five in a share ``hold`` of its close finishes, drawn for each game, and in the rest its
  template plays on. ``closing_on`` gives the chance this leaves each player of being on the floor,
  which is what the backtest scores.
- **A player's closing share** is his own (B8) pulled toward the league's share for his place in
  tonight's minutes by ``prior_games`` close finishes. Where the context has no league share it is
  pulled toward his minutes as a share of the game.
- **When.** ``closes`` says, step by step, whether a team is closing: it begins at the first step
  inside the last five minutes at which the team is within ``close_margin`` points, ahead or
  behind, and stays on to the end of regulation whatever the margin does. While it is on, the
  drawn five is on the floor in place of the template's.
- **Overtime (H8).** The drawn closing five plays overtime, whether or not regulation's finish
  was called close.

A member who has fouled out is replaced as any player is (``swish.models.foul_trouble``'s
``stand_ins``), and a bench emptied (``swish.models.benching``) stays emptied: a game decided with
five minutes left isn't close. A player benched for foul trouble in the fourth quarter is back
with ``late_minutes`` left, which is when the closing five come on.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.closing import (
    CLOSE_MARGIN,
    FIRST_STEP,
    FROM_HISTORY,
    HOLD,
    MEMBER_OUT,
    PRIOR_GAMES,
    SHARE,
    ClosingFives,
)
from swish.features.rotations import ON_THE_FLOOR
from swish.models.baseline import REGULATION_MINUTES
from swish.models.rotation import Night, tonight

__all__ = ["UNITS", "Closing", "closes", "closing_chances", "closing_for", "closing_on", "closing_shares"]

# How many closing fives a team is given for one set of players in uniform, at most.
UNITS = 10
# Where the context has no margin for a close finish, none is close.
_NEVER = -1.0


@dataclass(frozen=True)
class Closing:
    """A team's closing fives for one set of players in uniform. ``fives`` is by five and seat:
    the place in ``player_ids`` of each of its players, in the order of the places. ``weights``
    add up to 1. A finish is close within ``close_margin`` points from ``first_step`` on, and the
    team closes it with a closing five in a share ``hold`` of its close finishes."""

    player_ids: tuple[int, ...]
    fives: np.ndarray
    weights: np.ndarray
    close_margin: float
    first_step: int
    hold: float = 1.0


def closing_shares(context: Context, night: Night) -> dict[int, float]:
    """The share of a close finish's last five minutes each player in uniform is expected on the
    floor for: his own (B8), pulled toward the prior for his place in tonight's minutes."""
    table = context.table("B8", ClosingFives)
    k = context.number("B8", PRIOR_GAMES) or 0.0
    own = {
        value.player_id: (value.number, value.sample or 0.0)
        for value in context.of("B8")
        if value.name == SHARE and value.team_id == night.team_id and value.number is not None
    }
    order = sorted(night.minutes, key=lambda player_id: (-night.minutes[player_id], player_id))
    shares = {}
    for place, player_id in enumerate(order):
        rank = min(place, len(table.rank_shares) - 1) if table is not None else 0
        if table is not None and table.rank_games[rank] > 0:
            prior = table.rank_shares[rank]
        else:
            prior = min(night.minutes[player_id] / REGULATION_MINUTES, 1.0)
        share, games = own.get(player_id, (0.0, 0.0))
        shares[player_id] = (share * games + k * prior) / (games + k) if games + k > 0 else prior
    return shares


def closing_for(
    context: Context,
    team_id: int,
    player_ids: Sequence[int],
    in_uniform: Sequence[bool],
    *,
    most: int = UNITS,
    from_history: bool | None = None,
) -> Closing:
    """A team's closing fives for tonight with some of its players in uniform: ``in_uniform`` says
    which of ``player_ids``, in their order, and the fives name each player by his place in them,
    as ``templates_for``'s do. ``from_history`` is the context's where it isn't given: the fives
    the team has closed with where it is on, and the five with the largest closing shares where it
    is off or the context doesn't say.

    Raises RotationError where fewer than five are in uniform.
    """
    playing = {int(player_id): bool(is_in) for player_id, is_in in zip(player_ids, in_uniform, strict=True)}
    night = tonight(context, team_id, playing)
    shares = closing_shares(context, night)
    # The likeliest to close first: by his share, then his minutes.
    order = sorted(shares, key=lambda player_id: (-shares[player_id], -night.minutes[player_id], player_id))
    table = context.table("B8", ClosingFives)
    member_out = context.number("B8", MEMBER_OUT)
    if from_history is None:
        from_history = bool(context.number("B8", FROM_HISTORY))
    weighed: defaultdict[tuple[int, ...], float] = defaultdict(float)
    if table is not None and from_history:
        for five, weight in zip(table.fives.get(team_id, ()), table.weights.get(team_id, ()), strict=True):
            here = [player_id for player_id in five if player_id in shares]
            gone = ON_THE_FLOOR - len(here)
            filled = [*here, *[player_id for player_id in order if player_id not in here][:gone]]
            weighed[tuple(sorted(filled))] += weight * (1.0 if member_out is None else member_out) ** gone
    if not sum(weighed.values()) > 0:
        weighed = defaultdict(float, {tuple(sorted(order[:ON_THE_FLOOR])): 1.0})
    kept = sorted(weighed, key=lambda five: (-weighed[five], five))[:most]
    place_of = {int(player_id): place for place, player_id in enumerate(player_ids)}
    weights = np.array([weighed[five] for five in kept], dtype=float)
    close_margin = context.number("B8", CLOSE_MARGIN)
    hold = context.number("B8", HOLD)
    return Closing(
        tuple(int(player_id) for player_id in player_ids),
        np.array([sorted(place_of[player_id] for player_id in five) for five in kept], dtype=np.int64),
        weights / weights.sum(),
        _NEVER if close_margin is None else close_margin,
        table.first_step if table is not None else FIRST_STEP,
        1.0 if hold is None else min(max(hold, 0.0), 1.0),
    )


def closes(closing: Closing, on: np.ndarray, margins: np.ndarray, step: int) -> np.ndarray:
    """Whether a team is closing after a step of regulation, in each of many games: ``on`` says
    whether it was before the step, and ``margins`` are its own as the step begins. It begins at a
    step of the last five minutes with the margin inside ``close_margin``, and stays on."""
    if step < closing.first_step:
        return np.asarray(on)
    return np.asarray(on | (np.abs(margins) <= closing.close_margin))


def closing_chances(closing: Closing) -> np.ndarray:
    """The chance that each player is one of the closing five, over a team's fives by their
    weights: by place."""
    chance = np.zeros(len(closing.player_ids))
    for five, weight in zip(closing.fives, closing.weights, strict=True):
        chance[five] += weight
    return chance


def closing_on(closing: Closing, templates: np.ndarray) -> np.ndarray:
    """The chance that each player is on the floor at each step of a close finish, by place and
    step: one of the closing five in a share ``hold`` of the finishes, and in the rest whatever
    ``templates`` give him at the step, as ``swish.models.rotation.on_the_floor`` does."""
    chance: np.ndarray = closing.hold * closing_chances(closing)[:, None] + (1.0 - closing.hold) * np.asarray(
        templates, dtype=float
    )
    return chance
