"""Double-doubles and triple-doubles: the chance of each from a run's simulated box scores.

The design is in the Pricer tab, under props: a milestone prop is priced by counting the simulated
games that reach it, as every prop is. The roadmap enables the two at stage 2 ("enable
double-double and triple-double pricing in pricer"), as stage 1 draws each statistic of a player
by itself and can't say how they move together. What was chosen is in
docs/decisions/2026-12-13-the-stage-2-gate.md.

A player has a double-double where two of his points, rebounds, assists, steals and blocks are 10
or more, and a triple-double where three are. A prop on either is settled only if he plays, so the
chance is over the simulated games he entered: ``milestone_chances`` gives it for each player of a
run, with how many games he entered, and ``milestones_of`` says which games reach each, for anyone
counting them another way.
"""

from dataclasses import dataclass

import numpy as np

from swish.simulator.output import Simulations

__all__ = ["CATEGORIES", "DOUBLE", "Milestone", "milestone_chances", "milestones_of"]

# The five counts a double-double and a triple-double are made of, by their names in the simulated
# box score, rebounds being the two kinds together.
CATEGORIES: tuple[tuple[str, ...], ...] = (("points",), ("oreb", "dreb"), ("ast",), ("stl",), ("blk",))
# What a count reaches to be one of the two or three.
DOUBLE = 10


@dataclass(frozen=True)
class Milestone:
    """One player's chances in a run: of a double-double and of a triple-double if he plays, and the
    simulated games he entered that they are counted over. Both are None where he entered none."""

    team_id: int
    player_id: int
    double_double: float | None
    triple_double: float | None
    entered: int


def milestones_of(sims: Simulations) -> tuple[np.ndarray, np.ndarray]:
    """By simulated game, team and place: whether each player reached a double-double and a
    triple-double."""
    reached = np.zeros(sims.stat("seconds").shape, dtype=np.int64)
    for names in CATEGORIES:
        count = np.zeros(reached.shape, dtype=np.int64)
        for name in names:
            count += sims.stat(name).astype(np.int64)
        reached += count >= DOUBLE
    doubles: np.ndarray = reached >= 2
    triples: np.ndarray = reached >= 3
    return doubles, triples


def milestone_chances(sims: Simulations) -> list[Milestone]:
    """Each rostered player's chance of a double-double and of a triple-double, over the simulated
    games he entered, in the order of team and place."""
    doubles, triples = milestones_of(sims)
    entered = sims.stat("seconds") > 0
    found = []
    roster = sims.roster
    for team, team_id in enumerate(roster.team_ids):
        for place, player_id in enumerate(roster.player_ids[team]):
            if not player_id:
                continue
            played = entered[:, team, place]
            count = int(played.sum())
            found.append(
                Milestone(
                    int(team_id),
                    int(player_id),
                    float(doubles[played, team, place].mean()) if count else None,
                    float(triples[played, team, place].mean()) if count else None,
                    count,
                )
            )
    return found
