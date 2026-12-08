"""The lineups parser's reader: what one copy of the NBA's daily lineups file says of each team.

The file lists the day's games, and under each team a row for each player it has something to say of.
A team's entry goes through three forms as the day goes on:

- **The expected five**, from the morning: five rows marked Expected, each with a position.
- **The active list**, about 50 minutes before the tip: a row for every player on the roster, marked
  Active or Inactive and with no position. The five starters are still marked Expected, and are listed
  a second time among the roster's rows.
- **The confirmed five**, about 20 minutes before the tip: the five rows with a position are now
  marked Confirmed.

So a row with a position is a starter, and a row without one says whether a player is active. The
reader turns a team's rows into one line for each player: whether he starts, and whether he is active
where the file says. An expected starter's own row says Active whatever the active list says of him,
so it counts for nothing.

A file is read whole or not at all. A status the reader doesn't know, a team with six starters or a
player listed under both teams raises an error that says what and where.

Nothing here opens a file or the database.
"""

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from swish.parsers.errors import ParserError

PARSER = "lineups"

SOURCE = "nba_lineups"
LINEUPS_FILE = "daily_lineups"
FILES = ((SOURCE, LINEUPS_FILE),)

EXPECTED = "expected"
CONFIRMED = "confirmed"
# Written by the builder, from the box score.
ACTUAL = "actual"
LINEUP_TYPES = (EXPECTED, CONFIRMED, ACTUAL)
# How long before the tip a team's confirmed five is taken to have been known, where no copy of the
# file from the day itself says: for a copy fetched long after, and for a five recovered from the box
# score.
CONFIRMED_BEFORE_TIP = timedelta(minutes=20)

# What the file writes in lineupStatus and rosterStatus.
_TYPES = {"Expected": EXPECTED, "Confirmed": CONFIRMED}
_ACTIVE = {"Active": True, "Inactive": False}
STARTERS = 5


@dataclass(frozen=True, order=True)
class Listed:
    """One player in a team's entry."""

    player_id: int
    # In the five. None when the entry names no five.
    is_starter: bool | None
    # On the active list. None when the entry has no active list and he isn't a confirmed starter.
    is_active: bool | None


@dataclass(frozen=True)
class TeamLineup:
    """What one copy of the file says of one team in one game."""

    team_id: int
    # Whether the five is expected or confirmed. An entry with no five is the confirmed active list.
    lineup_type: str
    # Whether the entry has the active list: a row for every player on the roster.
    has_active_list: bool
    # In the order of their IDs.
    players: tuple[Listed, ...]


@dataclass(frozen=True)
class GameLineups:
    """One game in the file. A team the file lists no player for is left out."""

    game_id: str
    teams: tuple[TeamLineup, ...]


def _fail(what: str) -> ParserError:
    return ParserError(what)


def _team(game_id: str, side: str, team: Any) -> TeamLineup | None:
    if not isinstance(team, dict) or not isinstance(team.get("teamId"), int):
        raise _fail(f"Game {game_id} has no {side} with a team ID.")
    team_id: int = team["teamId"]
    where = f"game {game_id}, team {team.get('teamAbbreviation') or team_id}"
    rows = team.get("players")
    if not isinstance(rows, list):
        raise _fail(f"In {where}, the players aren't a list.")
    starters: dict[int, str] = {}
    listed: dict[int, bool] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("personId"), int):
            raise _fail(f"In {where}, a player has no ID: {row}.")
        player_id: int = row["personId"]
        name = row.get("playerName") or player_id
        lineup_type = _TYPES.get(str(row.get("lineupStatus")))
        is_active = _ACTIVE.get(str(row.get("rosterStatus")))
        if lineup_type is None or is_active is None:
            raise _fail(
                f"In {where}, {name} has the lineup status {row.get('lineupStatus')!r} and the roster "
                f"status {row.get('rosterStatus')!r}. The reader knows Expected and Confirmed, and "
                "Active and Inactive."
            )
        if row.get("position"):
            if player_id in starters:
                raise _fail(f"In {where}, {name} is listed as a starter twice.")
            if not is_active:
                raise _fail(f"In {where}, {name} is a starter whose own row says Inactive.")
            starters[player_id] = lineup_type
        else:
            if player_id in listed:
                raise _fail(f"In {where}, {name} is on the active list twice.")
            if lineup_type != CONFIRMED:
                raise _fail(f"In {where}, {name} is marked Expected and has no position.")
            listed[player_id] = is_active
    if not starters and not listed:
        return None
    if len(starters) > STARTERS:
        raise _fail(f"In {where}, {len(starters)} players have a position. A team starts {STARTERS}.")
    types = set(starters.values())
    if len(types) > 1:
        raise _fail(f"In {where}, some starters are marked Expected and some Confirmed.")
    lineup_type = types.pop() if types else CONFIRMED
    players = tuple(
        Listed(
            player_id,
            (player_id in starters) if starters else None,
            # A confirmed starter is active. An expected one is only as active as the list says.
            listed.get(player_id, True if lineup_type == CONFIRMED else None),
        )
        for player_id in sorted(starters.keys() | listed.keys())
    )
    return TeamLineup(team_id, lineup_type, bool(listed), players)


def read_lineups(content: bytes) -> tuple[GameLineups, ...]:
    """Every game in one copy of the lineups file, in the file's order."""
    try:
        whole = json.loads(content)
    except ValueError as error:
        raise _fail(f"The file isn't JSON: {error}.") from None
    if not isinstance(whole, dict) or not isinstance(whole.get("games"), list):
        raise _fail("The file has no list of games.")
    games: list[GameLineups] = []
    seen: set[str] = set()
    for game in whole["games"]:
        if not isinstance(game, dict) or not isinstance(game.get("gameId"), str) or not game["gameId"]:
            raise _fail(f"A game has no ID: {str(game)[:80]}.")
        game_id: str = game["gameId"]
        if game_id in seen:
            raise _fail(f"Game {game_id} is in the file twice.")
        seen.add(game_id)
        teams = [
            team
            for side in ("awayTeam", "homeTeam")
            if (team := _team(game_id, side, game.get(side))) is not None
        ]
        if len(teams) == 2:
            if teams[0].team_id == teams[1].team_id:
                raise _fail(f"Game {game_id} lists team {teams[0].team_id} on both sides.")
            both = {player.player_id for player in teams[0].players} & {
                player.player_id for player in teams[1].players
            }
            if both:
                raise _fail(f"Game {game_id} lists player {min(both)} under both teams.")
        games.append(GameLineups(game_id, tuple(teams)))
    return tuple(games)
