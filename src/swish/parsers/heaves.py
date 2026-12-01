"""Which shots are end-of-period heaves.

A heave is a long shot thrown as a period runs out. From the 2025-26 season the NBA takes a missed one
off the shooter's line: the play-by-play logs it as its own action, `heave`, credited to the team with
no player, and the box score leaves it out of the player's attempts and out of the team's. Before
2025-26 the same shot is an ordinary missed three by the player who threw it.

So that a heave means the same thing in every season, the rule here is the league's own, read from the
shot and not from the season:

- **Marked by the feed:** an action the feed logs as a heave is one. It has a team, a clock and a
  distance, and no player, no location and no result. The zone label the feed puts on it is wrong, and
  nothing should be read from it.
- **By time and distance:** any other shot taken with 3 seconds or less left in a period, from 36 feet
  or more, is one too, made or missed. A made one stays the shooter's basket in every season. A missed
  one stays the shooter's miss in the box score before 2025-26.

The league's rule also asks that the play began in the backcourt, which the feed doesn't record. In
the 1,322 games of 2025-26 the feed marked 1,159 heaves, 1,154 of them from 36 feet or more and all
with 3 seconds or less left, in every period including the fourth and overtime. Only 28 missed shots
that long and that late were left with the shooter, so time and distance reproduce the league's
marking closely. The four seasons before hold 626 to 769 such shots each, against 1,214 in 2025-26:
players throw about twice as many now that a miss costs them nothing, and make no more of them.

Nothing here reads a file. The event parser and the chance builder pass in the feed's actions.
"""

import re
from collections.abc import Mapping
from typing import Any

# The league's rule: at least this far from the basket, with no more than this left in the period.
HEAVE_FEET = 36.0
HEAVE_SECONDS = 3.0

# The feed writes the time left in a period as PT00M00.30S.
_CLOCK = re.compile(r"PT(\d+)M(\d+(?:\.\d+)?)S")

# The live feed's field goals. Its heave is a third action type, and PlayByPlayV3 writes it Heave.
_SHOTS = frozenset({"2pt", "3pt"})


def clock_seconds(text: Any) -> float | None:
    """The seconds left in the period, from the feed's clock, such as PT00M00.30S."""
    match = _CLOCK.fullmatch(text) if isinstance(text, str) else None
    return int(match.group(1)) * 60 + float(match.group(2)) if match else None


def is_team_heave(action: Mapping[str, Any]) -> bool:
    """Whether the feed itself logs this action as a heave, credited to the team with no player.

    It is a missed field goal attempt that belongs to no player, and it counts in no box score total.
    The action after it is a block by a named player or the rebound, which links back to it.
    """
    kind = action.get("actionType")
    return isinstance(kind, str) and kind.lower() == "heave"


def is_heave(action: Mapping[str, Any]) -> bool:
    """Whether a play-by-play action is an end-of-period heave, in any season.

    True for the feed's own heave action, and for a field goal attempt, made or missed, from
    `HEAVE_FEET` or more with `HEAVE_SECONDS` or less left in its period.
    """
    if is_team_heave(action):
        return True
    if action.get("actionType") not in _SHOTS:
        return False
    left, distance = clock_seconds(action.get("clock")), action.get("shotDistance")
    if left is None or isinstance(distance, bool) or not isinstance(distance, int | float):
        return False
    return left <= HEAVE_SECONDS and distance >= HEAVE_FEET
