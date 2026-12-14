"""The checks on every run: rules that hold in every simulated game whatever the models say.

The design is in the Simulator tab, under "Checks on every run". A failure here is always a bug, in
the loop or in what it was handed, and a run that fails is never priced.

Each check counts the simulated games that break its rule:

- **minutes**: each team's seconds sum to five players for regulation and each overtime the game
  went to. Every step gives the half minute to five different players, so a step with four or six
  shows here too.
- **scoring**: a team's points are the sum of its players' points and of its periods, and a
  player's points are two for each made field goal, one more for each made three and one for each
  made free throw.
- **counts**: makes never exceed attempts, a player's assists never exceed his teammates' made
  baskets, and the rebounds of a team's misses, by either side's players or credited to either
  team, are as many as its misses that stayed in play.
- **possessions**: the two teams' possessions are within one of each other in every period.
- **players**: nobody has more than six fouls, plays after fouling out or plays past a minutes cap
  entered by hand, and a player who isn't active has an empty line and didn't start. A team left
  with nobody to send on for a player who fouled out keeps him on the floor by the rule, so that
  team is let through on fouling out, and the other team is still held to it.
- **result**: no game ends tied.

Stage 1 plays no game: its lines are drawn one player at a time and don't add up to the team's
drawn score. Only the last two rules are asked of it.
"""

from dataclasses import dataclass

import numpy as np

from swish.simulator import output
from swish.simulator.output import Simulations
from swish.simulator.rotation import (
    AWAY,
    FOULS_OUT,
    HOME,
    ON_THE_FLOOR,
    OVERTIME_STEPS,
    REGULATION_STEPS,
    STEP_SECONDS,
)

MINUTES, SCORING, COUNTS, POSSESSIONS, PLAYERS, RESULT = (
    "minutes", "scoring", "counts", "possessions", "players", "result",
)  # fmt: skip
# The rules asked of a game that was played, and of stage 1's draws.
PLAYED = (MINUTES, SCORING, COUNTS, POSSESSIONS, PLAYERS, RESULT)
DRAWN = (PLAYERS, RESULT)


@dataclass(frozen=True)
class Check:
    """One rule, and how many of a run's simulated games break it."""

    name: str
    failed: int

    @property
    def passed(self) -> bool:
        return self.failed == 0


def _minutes(sims: Simulations) -> np.ndarray:
    owed = (REGULATION_STEPS + OVERTIME_STEPS * sims.overtimes.astype(np.int64)) * STEP_SECONDS * ON_THE_FLOOR
    played = sims.stat(output.SECONDS).astype(np.int64).sum(axis=2)
    return (played != owed[:, None]).any(axis=1)


def _scoring(sims: Simulations) -> np.ndarray:
    assert sims.periods is not None
    points = sims.stat(output.POINTS).astype(np.int64)
    made = 2 * sims.stat(output.FGM).astype(np.int64) + sims.stat(output.FG3M) + sims.stat(output.FTM)
    team = sims.points.astype(np.int64)
    wrong = (points.sum(axis=2) != team) | (sims.periods.astype(np.int64).sum(axis=2) != team)
    return wrong.any(axis=1) | (points != made).any(axis=(1, 2))


def _counts(sims: Simulations) -> np.ndarray:
    stat = {name: sims.stat(name).astype(np.int64) for name in sims.stats}
    over = (
        (stat[output.FGM] > stat[output.FGA])
        | (stat[output.FG3M] > stat[output.FG3A])
        | (stat[output.FG3A] > stat[output.FGA])
        | (stat[output.FG3M] > stat[output.FGM])
        | (stat[output.FTM] > stat[output.FTA])
        | (stat[output.AST] > stat[output.FGM].sum(axis=2, keepdims=True) - stat[output.FGM])
        | (sims.lines < 0).any(axis=3)
    ).any(axis=(1, 2))
    # The rebounds of one team's misses: its own players' and its own team rebounds on the
    # offensive glass, the other side's on the defensive.
    in_play = sims.team_stat(output.MISSES_IN_PLAY).astype(np.int64)
    rebounds = (
        stat[output.OREB].sum(axis=2)
        + sims.team_stat(output.TEAM_OREB)
        + stat[output.DREB].sum(axis=2)[:, ::-1]
        + sims.team_stat(output.TEAM_DREB).astype(np.int64)[:, ::-1]
    )
    misses = (stat[output.FGA] - stat[output.FGM] + stat[output.FTA] - stat[output.FTM]).sum(axis=2)
    return over | (rebounds != in_play).any(axis=1) | (in_play > misses).any(axis=1)


def _possessions(sims: Simulations) -> np.ndarray:
    assert sims.possessions is not None
    apart = sims.possessions[:, HOME].astype(np.int64) - sims.possessions[:, AWAY]
    return (np.abs(apart) > 1).any(axis=1) | (sims.possessions < 0).any(axis=(1, 2))


def _players(sims: Simulations) -> np.ndarray:
    idle = ~sims.active
    wrong = (idle[..., None] & (sims.lines != 0)).any(axis=(1, 2, 3)) | (idle & sims.started).any(axis=(1, 2))
    if output.PF in sims.stats:
        wrong |= (sims.stat(output.PF) > FOULS_OUT).any(axis=(1, 2))
    if sims.fouled_out_at is not None and sims.short_handed is not None:
        out = sims.fouled_out_at >= 0
        after = out & (sims.stat(output.SECONDS) != sims.fouled_out_at)
        wrong |= (after.any(axis=2) & ~sims.short_handed).any(axis=1)
    if sims.caps is not None:
        # A team with nobody free to come on keeps a capped player on, as one who has fouled out.
        over = (sims.stat(output.SECONDS) > sims.caps).any(axis=2)
        wrong |= (
            (over & ~sims.short_handed).any(axis=1) if sims.short_handed is not None else over.any(axis=1)
        )
    return wrong


def _result(sims: Simulations) -> np.ndarray:
    return sims.points[:, HOME] == sims.points[:, AWAY]


_RULES = {
    MINUTES: _minutes,
    SCORING: _scoring,
    COUNTS: _counts,
    POSSESSIONS: _possessions,
    PLAYERS: _players,
    RESULT: _result,
}


def broken(sims: Simulations, name: str) -> np.ndarray:
    """By game, whether it breaks one rule."""
    return _RULES[name](sims)


def check(sims: Simulations) -> tuple[Check, ...]:
    """Every rule asked of a run's stage, each with the number of simulated games that break it."""
    asked = DRAWN if sims.periods is None else PLAYED
    return tuple(Check(name, int(broken(sims, name).sum())) for name in asked)


def all_passed(checks: tuple[Check, ...]) -> bool:
    return all(one.passed for one in checks)
