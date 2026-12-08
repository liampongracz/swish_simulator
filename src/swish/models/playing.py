"""Who plays, once a team has posted its lineup or the user has said: each player's chance of
playing tonight.

The design is in the Models tab, under "Part 1: who plays", at "Pre-tip". What was chosen here is in
docs/decisions/2026-12-08-posted-lineups.md and docs/decisions/2026-12-08-manual-availability.md.

Until a team posts anything, a player's chance of playing is the feature builder's (A2): what his
injury status and his history say. The NBA's lineups file then says more (A5), and what it says
replaces that chance for the players it names:

1. A player on a team's active list as inactive doesn't play.
2. One on it as active is available as often as the league's players who dressed have been, which is
   nearly always. The few who weren't dressed and sat for an injury.
3. A player in a team's confirmed five plays.

Last comes the user's own word (A6): an availability override in force for the player replaces
whatever the chance was. The feature builder leaves out an override the posted lineup has overtaken,
so the one that reaches here is newer than anything the team has said.

``chances_of_playing`` is that, and every model reads the chance of playing through it. So a registry
without A5 gives the chance of playing as the injury report alone has it, which is what the posted
lineup is scored against, and one without A6 gives the model alone.

``confirmed_fives`` is the five of each team that has confirmed one. It replaces the projected five,
and its players are sure to enter the game.
"""

from collections import defaultdict

from swish.features import Context
from swish.features.availability import CONFIRMED


def chances_of_playing(context: Context) -> dict[int, float]:
    """Each player's chance of being available tonight, by player: the feature builder's, replaced
    for a player his team's posted lineup names, and then for one the user has an override in force
    for. A player with none of them isn't in it."""
    found: dict[int, float] = {}
    for value in context.of("A2"):
        if value.name == "chance" and value.number is not None and value.player_id is not None:
            found[value.player_id] = value.number
    posted = context.of("A5")
    active = next((value.number for value in posted if value.name == "active_chance"), None)
    for value in posted:
        if value.name == "active" and value.number is not None and value.player_id is not None:
            found[value.player_id] = (1.0 if active is None else active) if value.number else 0.0
    for value in posted:
        if value.name == "starter" and value.number and value.player_id is not None:
            found[value.player_id] = 1.0
    for value in context.of("A6"):
        if value.name == "chance" and value.number is not None and value.player_id is not None:
            found[value.player_id] = value.number
    return found


def confirmed_fives(context: Context) -> dict[int, frozenset[int]]:
    """The five of each team that has confirmed one, by team. A team that has posted nothing, or
    whose five is still only expected, isn't in it."""
    posted = context.of("A5")
    confirmed = {value.team_id for value in posted if value.name == "five" and value.text == CONFIRMED}
    fives: defaultdict[int, set[int]] = defaultdict(set)
    for value in posted:
        if value.name == "starter" and value.number and value.team_id in confirmed:
            assert value.team_id is not None and value.player_id is not None
            fives[value.team_id].add(value.player_id)
    return {team_id: frozenset(five) for team_id, five in sorted(fives.items())}
