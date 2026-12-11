"""Who is on the floor: the two teams' players, and a plan of the five each has out at every step.

The design is in the Simulator tab, under "One simulated game" and "Inputs". What was chosen here
is in docs/decisions/2026-12-11-the-loop-at-league-rates.md.

The clock moves in half-minute steps, 96 in regulation and 10 in each overtime, and the ten players
are fixed within a step. At step S2 the rotation isn't modeled: a ``Plan`` says who is out at each
step, and every simulated game follows it. ``replayed`` makes the plan of a game that was played,
from its stints, with each substitution moved to the half minute. ``made_up`` makes one for the
tests and the timing run. The rotation model of step S3 takes the plan's place inside the loop.

A team's players each have a **place**, a whole number from zero, and every array of the loop is by
team and place. The home team is team 0 and the visitor team 1.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.simulator.errors import SimulatorError

HOME, AWAY = 0, 1
ON_THE_FLOOR = 5
STEP_SECONDS = 30
QUARTERS = 4
QUARTER_STEPS = 24
OVERTIME_STEPS = 10
REGULATION_STEPS = QUARTERS * QUARTER_STEPS
# The most fouls a player has: his sixth is his last.
FOULS_OUT = 6


@dataclass(frozen=True)
class Roster:
    """The players of the two teams of one game. ``player_ids`` is by team and place, and holds 0
    in a place nobody has, which the shorter of two rosters ends with."""

    team_ids: tuple[int, int]
    player_ids: np.ndarray

    def __post_init__(self) -> None:
        ids = self.player_ids
        if ids.ndim != 2 or ids.shape[0] != 2 or ids.shape[1] < ON_THE_FLOOR:
            raise SimulatorError("A roster is two teams' players, each with a place, at least five a team.")
        for team in (HOME, AWAY):
            held = ids[team][ids[team] != 0]
            if len(held) < ON_THE_FLOOR or len(set(held.tolist())) != len(held):
                raise SimulatorError(
                    f"Team {self.team_ids[team]} needs five players or more, each named once."
                )

    @property
    def places(self) -> int:
        """How many places each team has."""
        return int(self.player_ids.shape[1])

    @property
    def held(self) -> np.ndarray:
        """By team and place, whether a player has the place."""
        return self.player_ids != 0


def roster_of(home_team_id: int, away_team_id: int, home: Sequence[int], away: Sequence[int]) -> Roster:
    """A roster from each team's players, in the order of their places."""
    places = max(len(home), len(away), ON_THE_FLOOR)
    ids = np.zeros((2, places), dtype=np.int64)
    ids[HOME, : len(home)] = home
    ids[AWAY, : len(away)] = away
    return Roster((home_team_id, away_team_id), ids)


@dataclass(frozen=True)
class Plan:
    """The five places each team has on the floor at every half-minute step of a game: by step and
    team. It covers regulation and any whole overtimes it was made with. An overtime past its end is
    played by the fives of its last step."""

    fives: np.ndarray

    def __post_init__(self) -> None:
        fives = self.fives
        if fives.ndim != 3 or fives.shape[1:] != (2, ON_THE_FLOOR):
            raise SimulatorError("A plan is five places for each of two teams at every step.")
        beyond = fives.shape[0] - REGULATION_STEPS
        if beyond < 0 or beyond % OVERTIME_STEPS:
            raise SimulatorError(
                f"A plan covers {REGULATION_STEPS} steps of regulation and {OVERTIME_STEPS} for each "
                f"overtime, and this one has {fives.shape[0]}."
            )
        ordered = np.sort(fives, axis=2)
        if fives.min() < 0 or (ordered[:, :, 1:] == ordered[:, :, :-1]).any():
            raise SimulatorError("A plan's five are five different places at every step.")

    @property
    def steps(self) -> int:
        return int(self.fives.shape[0])

    def at(self, step: int) -> np.ndarray:
        """The two fives at a step, counted from the tip."""
        return self.fives[min(step, self.steps - 1)]

    def seconds(self, places: int) -> np.ndarray:
        """By team and place, the seconds the plan has each on the floor."""
        played = np.zeros((2, places), dtype=np.int64)
        for team in (HOME, AWAY):
            np.add.at(played[team], self.fives[:, team, :].ravel(), STEP_SECONDS)
        return played


def fits(plan: Plan, roster: Roster) -> None:
    """Raises SimulatorError where the plan has a place on the floor that no player of the roster
    holds."""
    for team in (HOME, AWAY):
        used = np.unique(plan.fives[:, team, :])
        if used.max() >= roster.places or not roster.held[team, used].all():
            raise SimulatorError(
                f"The plan puts a place of team {roster.team_ids[team]} on the floor that nobody has."
            )


@dataclass(frozen=True)
class Stint:
    """A stretch of a played game with the same ten on the floor, as a row of core.stints: its
    start and end in seconds from the tip, and each team's five."""

    start_seconds: float
    end_seconds: float
    home_player_ids: tuple[int, ...]
    away_player_ids: tuple[int, ...]


def _steps_of(seconds: float) -> int:
    steps = round(seconds / STEP_SECONDS)
    beyond = steps - REGULATION_STEPS
    if beyond < 0 or beyond % OVERTIME_STEPS or abs(steps * STEP_SECONDS - seconds) > 1.0:
        raise SimulatorError(
            f"The stints end {seconds:.1f} seconds from the tip, which is no whole game: regulation is "
            f"{REGULATION_STEPS * STEP_SECONDS} seconds and an overtime {OVERTIME_STEPS * STEP_SECONDS}."
        )
    return steps


def replayed(
    home_team_id: int, away_team_id: int, stints: Sequence[Stint]
) -> tuple[Roster, Plan]:  # fmt: skip
    """The roster and the plan of a game that was played, from its stints.

    A step is given the ten who were on the floor for most of it, which moves each substitution to
    the nearest half minute. A team's places go to its players in the order they first came on, so
    its starters have the first five.

    Raises SimulatorError for stints that don't have five a side or don't cover a whole game.
    """
    ordered = sorted(stints, key=lambda stint: (stint.start_seconds, stint.end_seconds))
    if not ordered:
        raise SimulatorError("The game has no stints, so there is no rotation to replay.")
    places: tuple[dict[int, int], dict[int, int]] = ({}, {})
    for stint in ordered:
        for team, five in ((HOME, stint.home_player_ids), (AWAY, stint.away_player_ids)):
            if len(set(five)) != ON_THE_FLOOR:
                raise SimulatorError(
                    f"A stint from {stint.start_seconds:.1f} seconds has {len(set(five))} players "
                    f"for a team, and a team plays five."
                )
            for player_id in five:
                places[team].setdefault(player_id, len(places[team]))
    steps = _steps_of(max(stint.end_seconds for stint in ordered))
    fives = np.zeros((steps, 2, ON_THE_FLOOR), dtype=np.int64)
    starts = np.array([stint.start_seconds for stint in ordered])
    ends = np.array([stint.end_seconds for stint in ordered])
    for step in range(steps):
        low, high = step * STEP_SECONDS, (step + 1) * STEP_SECONDS
        shared = np.minimum(ends, high) - np.maximum(starts, low)
        most = int(np.argmax(shared))
        if shared[most] <= 0:
            if step == 0:
                raise SimulatorError("No stint covers the game's first half minute.")
            # No stint has any of this half minute: the ten of the one before stay on.
            fives[step] = fives[step - 1]
            continue
        stint = ordered[most]
        fives[step, HOME] = sorted(places[HOME][player_id] for player_id in stint.home_player_ids)
        fives[step, AWAY] = sorted(places[AWAY][player_id] for player_id in stint.away_player_ids)
    roster = roster_of(home_team_id, away_team_id, list(places[HOME]), list(places[AWAY]))
    return roster, Plan(fives)


def made_up(places: int = 10, overtimes: int = 0) -> Plan:
    """A plan nobody played, for the tests and the timing run: each team's first five start, and
    each gives a third of every quarter to the teammate five places on, one after another."""
    if places < 2 * ON_THE_FLOOR:
        raise SimulatorError(f"The made-up plan needs ten places a team, and {places} were given.")
    steps = REGULATION_STEPS + overtimes * OVERTIME_STEPS
    fives = np.zeros((steps, 2, ON_THE_FLOOR), dtype=np.int64)
    for step in range(steps):
        within = step % QUARTER_STEPS if step < REGULATION_STEPS else 0
        for spot in range(ON_THE_FLOOR):
            rests = (within + 3 * spot) % QUARTER_STEPS >= 2 * QUARTER_STEPS // 3
            fives[step, :, spot] = spot + ON_THE_FLOOR if rests else spot
    return Plan(fives)
