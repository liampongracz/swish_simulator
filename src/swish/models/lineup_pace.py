"""Lineup pace: what the five on offense add to how long a chance takes, beyond their team's pace.
Part of step 2.3 of the possession model.

The design is in the Possession model tab, under "The draws": the first draw of a chance is how
long it takes, it starts from both teams' pace (E1), and lineup pace (F8) moves it. What was
chosen is in docs/decisions/2026-12-11-lineup-pace.md.

Each player has an effect in seconds on the first chance of his team's possessions, fitted across
the league with the teams' own pace in the fit. A team's pace holds its usual lineups already, so
what a five adds is the sum of its players' effects less the sum its team usually has on the
floor.

- ``lineup_pace_of`` reads a context once for some players and lays their effects out by place,
  as ``swish.models.laid_out`` lays the rates out.
- ``more_seconds`` gives, for many chances at once, the seconds the five on offense add.
  ``swish.models.tempo.first_chance_seconds`` and ``length_scale`` take it as their last
  argument.

Nothing is moved where it can't be sized. A context built without F8 has a weight of 0. A player
the context says nothing of has no effect, and a team with no usual sum is moved by nothing.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.shares import LINEUP_WEIGHT
from swish.models.errors import ModelError

__all__ = ["LineupPace", "lineup_pace_of", "more_seconds"]

# No five is taken to add or take more than this many seconds.
_MOST = 3.0


@dataclass(frozen=True)
class LineupPace:
    """What lineup pace moves, for some players, by place. ``effects`` is each player's effect in
    seconds, 0 for one the context says nothing of. ``usual`` is the sum each team usually has on
    the floor, by team. ``weight`` is how much of it is used."""

    player_ids: tuple[int, ...]
    effects: np.ndarray
    usual: dict[int, float]
    weight: float


def lineup_pace_of(context: Context, player_ids: Sequence[int]) -> LineupPace:
    """What the context says of these players' effects on a chance's length and of each team's
    usual sum, by place. A context without F8 gives a weight of 0."""
    ids = tuple(int(player_id) for player_id in player_ids)
    effects: dict[int, float] = {}
    usual: dict[int, float] = {}
    for value in context.of("F8"):
        if value.number is None:
            continue
        if value.name == "pace_effect" and value.player_id is not None:
            effects[value.player_id] = value.number
        elif value.name == "usual_lineup_pace" and value.team_id is not None:
            usual[value.team_id] = value.number
    return LineupPace(
        ids,
        np.array([effects.get(player_id, 0.0) for player_id in ids], dtype=float),
        usual,
        context.number("F8", LINEUP_WEIGHT) or 0.0,
    )


def more_seconds(given: LineupPace, offense_team_id: np.ndarray | int, five: np.ndarray) -> np.ndarray:
    """The seconds the five on offense add to a first chance, beyond their team's pace, for each
    of n chances: the sum of the five's effects less the sum the team usually has on the floor,
    times the weight. ``five`` is n by 5 places in ``given.player_ids`` and ``offense_team_id``
    the team with the ball, one for all or one for each chance. A team with no usual sum is moved
    by nothing.

    Raises ModelError if ``five`` isn't five places for each chance.
    """
    five = np.asarray(five)
    if five.ndim != 2 or five.shape[1] != 5:
        raise ModelError(
            f"more_seconds was handed fives of shape {five.shape}. It takes five places for each chance."
        )
    teams = np.broadcast_to(np.asarray(offense_team_id), (len(five),))
    usual = np.array([given.usual.get(int(team_id), np.nan) for team_id in teams], dtype=float)
    apart = given.effects[five].sum(axis=1) - usual
    moved: np.ndarray = np.clip(given.weight * np.nan_to_num(apart), -_MOST, _MOST)
    return moved
