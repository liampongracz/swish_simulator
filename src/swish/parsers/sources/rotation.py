"""The rotation parser: each player's spells on the floor, from GameRotation.

GameRotation is a stats.nba.com file with a table for each team. A row is one spell: the player, when
he came on and went off, counted in tenths of a second from the tip, and what he and his team scored
in that time.

A spell that starts and ends at the same moment is left out. The NBA lists one when a player is sent
on and taken off again at one stoppage, about 150 to 250 times a season.

Nothing here opens a file or the database.
"""

import json
from dataclasses import dataclass
from typing import Any

from swish.parsers.errors import ParserError

PARSER = "rotation"

SOURCE = "nba_stats"
ROTATION = "gamerotation"
FILES = ((SOURCE, ROTATION),)

_TABLES = ("AwayTeam", "HomeTeam")
_COLUMNS = ("GAME_ID", "TEAM_ID", "PERSON_ID", "IN_TIME_REAL", "OUT_TIME_REAL", "PLAYER_PTS", "PT_DIFF")
# The file counts time in tenths of a second.
_PER_SECOND = 10


@dataclass(frozen=True)
class Spell:
    """One stretch a player spent on the floor, in seconds of game time from the tip."""

    player_id: int
    team_id: int
    in_seconds: float
    out_seconds: float
    # His points and his team's margin in the spell. None where the file leaves them blank.
    points: int | None
    point_diff: int | None

    @property
    def seconds(self) -> float:
        return self.out_seconds - self.in_seconds


@dataclass(frozen=True)
class Rotation:
    """The spells of one game, the away team's first."""

    game_id: str
    away_team_id: int
    home_team_id: int
    spells: tuple[Spell, ...]

    def of(self, team_id: int) -> list[Spell]:
        return [spell for spell in self.spells if spell.team_id == team_id]

    def seconds_by_player(self) -> dict[int, float]:
        played: dict[int, float] = {}
        for spell in self.spells:
            played[spell.player_id] = played.get(spell.player_id, 0.0) + spell.seconds
        return played

    def points_by_team(self) -> dict[int, int | None]:
        """Each team's points as its spells credit them. None for a team with a blank among them."""
        credited: dict[int, int | None] = {}
        for team_id in (self.away_team_id, self.home_team_id):
            points = [spell.points for spell in self.of(team_id)]
            credited[team_id] = None if None in points else sum(point for point in points if point)
        return credited

    def problems(self, game_seconds: int) -> list[str]:
        """Where the spells don't put five players a side on the floor for the whole game. Empty when
        they do."""
        found = []
        for name, team_id in (("away", self.away_team_id), ("home", self.home_team_id)):
            spells = self.of(team_id)
            wrong = _seconds_without_five(spells, game_seconds)
            if wrong:
                found.append(
                    f"the {name} team doesn't have five players on the floor for {wrong:,.1f} seconds"
                )
            if any(spell.out_seconds < spell.in_seconds for spell in spells):
                found.append(f"the {name} team has a spell that ends before it starts")
            by_player: dict[int, list[Spell]] = {}
            for spell in sorted(spells, key=lambda spell: spell.in_seconds):
                earlier = by_player.setdefault(spell.player_id, [])
                if earlier and earlier[-1].out_seconds > spell.in_seconds:
                    found.append(f"the {name} team has player {spell.player_id} in two spells at once")
                earlier.append(spell)
        return found


def _seconds_without_five(spells: list[Spell], game_seconds: int) -> float:
    """How much of the game has more or fewer than five of these spells running."""
    changes = sorted(
        [(spell.in_seconds, 1) for spell in spells] + [(spell.out_seconds, -1) for spell in spells]
    )
    on_floor, since, wrong = 0, 0.0, 0.0
    for at, change in changes:
        if at > since:
            if on_floor != 5:
                wrong += min(at, game_seconds) - min(since, game_seconds)
            since = at
        on_floor += change
    # Time past the end of the game, and time the spells never reach.
    last = max((spell.out_seconds for spell in spells), default=0.0)
    return round(wrong + abs(game_seconds - last), 1)


def _number(value: Any) -> int | None:
    return None if value is None else round(float(value))


def read_rotation(content: bytes) -> Rotation:
    """Every spell of a game that has any length."""
    try:
        tables = {table["name"]: table for table in json.loads(content)["resultSets"]}
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ParserError("The rotation is not valid JSON.") from None
    except (KeyError, TypeError):
        raise ParserError('The rotation has no "resultSets" part.') from None
    spells: list[Spell] = []
    teams: list[int] = []
    games: set[str] = set()
    try:
        for name in _TABLES:
            if name not in tables:
                raise ParserError(f"The rotation has no {name} table.")
            headers = list(tables[name]["headers"])
            missing = [column for column in _COLUMNS if column not in headers]
            if missing:
                raise ParserError(f"The rotation's {name} table has no {missing[0]} column.")
            game, team, player, start, end, points, diff = (headers.index(column) for column in _COLUMNS)
            rows = list(tables[name]["rowSet"])
            if not rows:
                raise ParserError(f"The rotation's {name} table lists no spells.")
            team_ids = {int(row[team]) for row in rows}
            if len(team_ids) != 1:
                raise ParserError(f"The rotation's {name} table holds more than one team.")
            teams.append(team_ids.pop())
            for row in rows:
                games.add(str(row[game]))
                in_seconds, out_seconds = float(row[start]) / _PER_SECOND, float(row[end]) / _PER_SECOND
                if in_seconds == out_seconds:
                    continue
                spells.append(
                    Spell(
                        player_id=int(row[player]),
                        team_id=teams[-1],
                        in_seconds=in_seconds,
                        out_seconds=out_seconds,
                        points=_number(row[points]),
                        point_diff=_number(row[diff]),
                    )
                )
    except (TypeError, ValueError, IndexError) as error:
        raise ParserError(
            f"The rotation isn't laid out as expected: {type(error).__name__}: {error}."
        ) from None
    if len(games) != 1 or teams[0] == teams[1]:
        raise ParserError("The rotation isn't one game between two teams.")
    return Rotation(games.pop(), teams[0], teams[1], tuple(spells))
