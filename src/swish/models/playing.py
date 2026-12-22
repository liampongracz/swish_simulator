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
and its players are sure to enter the game. A starter the user has ruled out since, a late scratch
in the warmup, is no longer one of them: ``ruled_out_starters`` has him, and
``swish.models.starters`` gives his place to a teammate.

``said_to_start`` is the user's word on who starts, a starter override (A6). It says nothing of
whether the player plays: ``swish.models.starters`` gives him his place in the games he is in uniform
for.
"""

from collections import defaultdict

from swish.features import Context
from swish.features.availability import CONFIRMED

# A chance within this of nothing or of certain is taken as settled.
UNSURE = 0.05


def chances_of_playing(context: Context) -> dict[int, float]:
    """Each player's chance of being available tonight, by player: the feature builder's, replaced
    for a player his team's posted lineup names, and then for one the user has an override in force
    for. A player with none of them isn't in it. They are worked out once for a context, and each
    caller is handed a dictionary of its own."""
    return dict(context.once("chances of playing", lambda: _worked_chances(context)))


def _worked_chances(context: Context) -> dict[int, float]:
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


def said_to_start(context: Context) -> dict[int, bool]:
    """By player, whether the user has said that he starts, true, or comes off the bench, false: the
    starter overrides in force (A6). The feature builder leaves out one the team has overtaken by
    confirming its five since. A player with none isn't in it."""
    return {
        value.player_id: value.number > 0
        for value in context.of("A6")
        if value.name == "starts" and value.number is not None and value.player_id is not None
    }


def _posted_fives(context: Context) -> dict[int, set[int]]:
    posted = context.of("A5")
    confirmed = {value.team_id for value in posted if value.name == "five" and value.text == CONFIRMED}
    fives: defaultdict[int, set[int]] = defaultdict(set)
    for value in posted:
        if value.name == "starter" and value.number and value.team_id in confirmed:
            assert value.team_id is not None and value.player_id is not None
            fives[value.team_id].add(value.player_id)
    return dict(fives)


def ruled_out_starters(context: Context) -> dict[int, frozenset[int]]:
    """The players of a confirmed five the user has ruled out since, by team: each has an
    availability override in force (A6) that leaves him next to no chance of playing. A team with
    none isn't in it."""
    out = {
        value.player_id
        for value in context.of("A6")
        if value.name == "chance" and value.number is not None and value.number < UNSURE
    }
    found = {team_id: frozenset(five & out) for team_id, five in sorted(_posted_fives(context).items())}
    return {team_id: gone for team_id, gone in found.items() if gone}


def confirmed_fives(context: Context) -> dict[int, frozenset[int]]:
    """The five of each team that has confirmed one, by team, without any of them the user has
    ruled out since. A team that has posted nothing, or whose five is still only expected, isn't
    in it."""
    out = ruled_out_starters(context)
    return {
        team_id: frozenset(five - out.get(team_id, frozenset()))
        for team_id, five in sorted(_posted_fives(context).items())
    }
