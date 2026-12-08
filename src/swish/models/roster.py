"""The roster adjustment: how far each team's rating moves for who is expected to play tonight.

The design is in the Features tab, at I3 and I4, and the build order's step 1.4. What was chosen
here is in docs/decisions/2026-12-08-the-roster-adjustment.md.

A team's offense and defense (I1) say how it has done with the players it has had. Tonight it may
have others: a regular is out, or one is back, or a trade has changed the roster. The feature
builder gives each player's impact (I3) and the impact of the lineups the team's rating was earned
with (I4). Here the same sum is worked out for tonight:

1. Each player's expected minutes are his minutes if he plays times his chance of entering the game.
2. The lineup's impact is the sum of the players' impact, each counted by his share of the team's
   expected minutes, times five, since five are on the floor.
3. The shift is that less the usual lineup's, times the weight in I4's entry. It is added to the
   team's offense and to its defense, each in points per 100 possessions.

A registry without I4 gives no shift, which is the team anchors alone and what the adjustment is
scored against.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass

from swish.features import Context

PLAYERS_ON_THE_FLOOR = 5


@dataclass(frozen=True)
class Shift:
    """How far one team's rating moves tonight, in points per 100 possessions: what is added to the
    points it scores and to the points it allows. A lower defense is the better one."""

    offense: float
    defense: float


def roster_weight(context: Context) -> float:
    """The number the roster adjustment is multiplied by, and 0 where the context has none."""
    return context.number("I4", "weight") or 0.0


def roster_shifts(context: Context, expected: Mapping[int, Mapping[int, float]]) -> dict[int, Shift]:
    """Each team's shift, by team, for the minutes ``expected`` of each of its players tonight. A
    team is left out where the context lacks its usual lineup, or none of the players expected to
    play has an impact."""
    weight = roster_weight(context)
    if not weight:
        return {}
    impact: dict[int, dict[str, float]] = {}
    for value in context.of("I3"):
        if value.player_id is not None and value.number is not None:
            impact.setdefault(value.player_id, {})[value.name] = value.number
    found = {}
    for team_id, minutes in expected.items():
        usual = [
            context.number("I4", f"usual_{kind}_per_100", team_id=team_id) for kind in ("offense", "defense")
        ]
        rated = {
            player_id: mine
            for player_id, mine in minutes.items()
            if mine > 0 and len(impact.get(player_id, {})) == len(usual)
        }
        total = math.fsum(rated.values())
        if total <= 0 or usual[0] is None or usual[1] is None:
            continue
        tonight = [
            PLAYERS_ON_THE_FLOOR
            * math.fsum(mine * impact[player_id][f"{kind}_per_100"] for player_id, mine in rated.items())
            / total
            for kind in ("offense", "defense")
        ]
        found[team_id] = Shift(weight * (tonight[0] - usual[0]), weight * (tonight[1] - usual[1]))
    return found
