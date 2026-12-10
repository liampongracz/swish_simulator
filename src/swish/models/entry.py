"""Who enters: each player's chance of entering a game he is available for.

The design is in the Models tab, under "Part 3: how long", at "Deep bench". What was chosen here is
in docs/decisions/2026-12-07-who-enters.md.

A star who is available plays, and the last man on the bench mostly doesn't. Between them it turns on
who else can play tonight: the tenth man enters most games when two regulars are out.

**How a player's chance of entering is made:**

1. His standing is his minutes a game over the last games he was available for, a game he didn't
   enter counting as none (B1).
2. His rank is among the teammates who can play tonight, by standing. A teammate ahead of him who
   may not play counts by his chance of playing (A2), so a rank is seldom a whole number.
3. The league's chance of entering is read for his band of games entered at the rank below his and at
   the rank above (B1), and taken between the two.

4. For a player ninth or lower in that order it is multiplied by how much likelier such a player has
   been to enter a game that ends in each band of margin (B1), weighed by the chance that tonight's
   ends in each (``swish.models.margin``): a bench empties in a blowout. It is held to 1.
"""

import math
from collections import defaultdict
from collections.abc import Sequence

from swish.features import Context
from swish.features.minutes import (
    ENTRY_RANKS,
    Standing,
    deep_group,
    entry_band,
    entry_of,
    in_order,
    margin_names,
    more_of,
)
from swish.models.playing import chances_of_playing
from swish.models.starters import settled_fives

DECIMALS = 6


def chance_at(table: dict[tuple[int, str], float], rank: float, band: str) -> float | None:
    """The league's chance of entering for one band at a rank that may fall between two: the chances
    at the ranks on either side of it, by how near it is to each. None where the table has neither."""
    low = min(max(math.floor(rank), 1), ENTRY_RANKS)
    high = min(low + 1, ENTRY_RANKS)
    below, above = table.get((low, band)), table.get((high, band))
    if below is None or above is None:
        return below if above is None else above
    share = min(max(rank - low, 0.0), 1.0)
    return (1 - share) * below + share * above


def entry_chances(context: Context, margins: Sequence[float] | None = None) -> dict[int, float]:
    """Each rostered player's chance of entering tonight's game if he is available, by player. Where
    the context has no chance of entering by rank, which is where the registry has it switched off
    or the league has no game yet, it holds only the players of a confirmed five, as ``settled_fives``
    has it.

    ``margins`` is the chance that the game ends in each band of margin, closest first. With it, and
    where the context says how much likelier a deep reserve is to enter in each, his chance is moved
    for them. Without it no chance is.
    """
    table: dict[tuple[int, str], float] = {}
    likelier: dict[tuple[str, str], float] = {}
    stood: defaultdict[int, dict[int, dict[str, float | None]]] = defaultdict(dict)
    for value in context.of("B1"):
        cell, deep = entry_of(value.name), more_of(value.name)
        if deep is not None and value.number is not None:
            likelier[deep] = value.number
            continue
        if cell is not None and value.number is not None:
            table[cell] = value.number
            continue
        if value.name not in ("standing_minutes", "standing_share"):
            continue
        if value.team_id is not None and value.player_id is not None:
            stood[value.team_id].setdefault(value.player_id, {})[value.name] = value.number
    # A player in his team's confirmed five (A5) enters, whatever his rank. So does the teammate who
    # takes the place of one the user has ruled out since (A6): he starts.
    starting = {player_id: 1.0 for five in settled_fives(context).values() for player_id in five}
    if not table:
        return starting
    playing = chances_of_playing(context)
    found: dict[int, float] = {}
    for _, players in sorted(stood.items()):
        standings: list[tuple[int, Standing | None]] = []
        for player_id, his in players.items():
            minutes, share = his.get("standing_minutes"), his.get("standing_share")
            standings.append(
                (player_id, None if minutes is None or share is None else Standing(minutes, share))
            )
        ahead = 0.0
        for player_id, standing in in_order(standings):
            chance = chance_at(table, 1 + ahead, entry_band(standing))
            group = deep_group(1 + ahead)
            if chance is not None and margins is not None and group is not None:
                times = math.fsum(
                    share * likelier.get((group, name), 1.0)
                    for share, name in zip(margins, margin_names(), strict=True)
                )
                chance = min(chance * times, 1.0)
            if chance is not None:
                found[player_id] = round(chance, DECIMALS)
            ahead += playing.get(player_id, 1.0)
    return found | starting
