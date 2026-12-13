"""How the margin and the time left move a team's makes: the game state (H1 and H2) in the possession
model.

The design is in the Features tab, under "H. Game state", and in the Possession model tab, where a
chance's draws take "game state (score margin, time remaining, period)". What was chosen is in
docs/decisions/2026-12-13-the-game-state.md.

A team with a lead scores a little less than its players do in general, and a team behind a little
more. H1 measures it in points for each 100 possessions, for each point of margin, in four bands of
the clock (H2). The possession model moves the log odds that each attempt of the team with the ball
goes in, by the slope of the band the chance is in, times the margin held to the feature's cap,
times the feature's weight, over what moving every attempt's log odds by 1 adds to a possession. So
a lead of 10 with a slope of -0.3 takes 3 points off each 100 possessions of the team that has it,
on average, and the possession that comes back adds them to the team behind.

``game_state`` reads a context's numbers once, and ``more_makes`` gives what is added to the log
odds of the makes of each chance, from the margin of the team with the ball and the seconds from
the tip. A band the feature gave no slope for moves nothing.

**Garbage time.** Once both benches are emptied, the design's league adjustment for those
stretches applies to every chance: ``garbage_time`` reads what H1 measured there, the points for
each 100 possessions beyond the ten players and the margin, as a number added to the log odds of
every attempt going in, over the same conversion, and the seconds for each possession over every
stint's, which multiplies the length of every chance. What was chosen is in
docs/decisions/2026-12-13-garbage-time.md.
"""

from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.game_state import BANDS, per_point_name

__all__ = ["GameState", "GarbageTime", "game_state", "garbage_time", "more_makes"]


@dataclass(frozen=True)
class GameState:
    """What a context says of the game state: where each band of the clock starts, in seconds from
    the tip, what one point of margin adds to the log odds of the makes of the team with the ball
    in each, with the weight in it, and the margin past which a lead says no more."""

    starts: np.ndarray
    per_point: np.ndarray
    cap: float


def _read(context: Context) -> GameState | None:
    weight = context.number("H1", "weight")
    conversion = context.number("H1", "points_per_log_odds")
    cap = context.number("H1", "margin_cap")
    if weight is None or conversion is None or cap is None or conversion <= 0 or weight == 0:
        return None
    slopes = [context.number("H1", per_point_name(band)) for band, _ in BANDS]
    if all(slope is None for slope in slopes):
        return None
    per_point = np.array([0.0 if slope is None else weight * slope / 100 / conversion for slope in slopes])
    return GameState(np.array([start for _, start in BANDS]), per_point, cap)


def game_state(context: Context) -> GameState | None:
    """What a game's context has of the game state, read once for the context. None where it has
    nothing to move a make by: a context built for stage 1 or without H1, one for a game before the
    league has a stint, or a weight of 0."""
    return context.once("the game state", lambda: _read(context))


def more_makes(given: GameState, margins: np.ndarray, seconds: np.ndarray | float) -> np.ndarray:
    """What is added to the log odds that an attempt goes in, for each chance: ``margins`` is the
    margin of the team with the ball in each, and ``seconds`` how far from the tip each is."""
    band = np.clip(np.searchsorted(given.starts, seconds, side="right") - 1, 0, given.starts.size - 1)
    moved: np.ndarray = given.per_point[band] * np.clip(margins, -given.cap, given.cap)
    return moved


@dataclass(frozen=True)
class GarbageTime:
    """What a context says of garbage time: what is added to the log odds of every attempt going in
    once both benches are emptied, and what the length of every chance is multiplied by."""

    makes: float
    pace: float


def _read_garbage(context: Context) -> GarbageTime | None:
    points = context.number("H1", "garbage_time_points")
    pace = context.number("H1", "garbage_time_pace")
    conversion = context.number("H1", "points_per_log_odds")
    if points is None or pace is None or conversion is None or conversion <= 0 or pace <= 0:
        return None
    return GarbageTime(points / 100 / conversion, pace)


def garbage_time(context: Context) -> GarbageTime | None:
    """What a game's context has of garbage time, read once for the context. None where it has
    nothing: a context built for stage 1 or without H1, or one for a game before the league has
    enough garbage time behind it."""
    return context.once("garbage time", lambda: _read_garbage(context))
