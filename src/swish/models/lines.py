"""The baseline's box score lines: what each player is expected to do in a game he plays.

The design is in the Models tab, under "The three stages", and the build order's step 1.5. What was
chosen here is in docs/decisions/2026-12-08-player-statistics.md.

The baseline plays no game. A player's line is his projected minutes (``player_minutes``) times what
he does for each minute (C12): his points, rebounds, assists, threes, steals, blocks and turnovers.
Like his minutes, the line is for a game he plays in, and his chance of entering is beside it.

The spread of each count around these averages, which the ranges and the props are priced from,
comes with the rest of step 1.5.
"""

from dataclasses import dataclass

from swish.features import Context
from swish.features.box_rates import STATS, rate_of
from swish.models.baseline import player_minutes

DECIMALS = 6


@dataclass(frozen=True)
class PlayerLine:
    """One player's expected box score line if he plays: his minutes, each count the context has a
    rate for, by statistic, and his chance of entering the game."""

    team_id: int
    player_id: int
    minutes: float
    counts: dict[str, float]
    chance: float


def player_lines(context: Context) -> list[PlayerLine]:
    """The line of each player the baseline gives minutes, in the order of team and player. A
    statistic the context has no rate for is left out of his counts."""
    rates = {(value.name, value.player_id): value.number for value in context.of("C12")}
    found = []
    for player in player_minutes(context):
        counts = {}
        for stat in STATS:
            rate = rates.get((rate_of(stat), player.player_id))
            if rate is not None:
                counts[stat] = round(player.minutes * rate, DECIMALS)
        found.append(PlayerLine(player.team_id, player.player_id, player.minutes, counts, player.chance))
    return found
