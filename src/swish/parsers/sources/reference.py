"""The reference parser: what each of the six reference files says about players.

All six are stats.nba.com tables, a list of column names and a list of rows:

- **The player index** lists every player there has been, with his position, height, weight, draft
  slot and first year. It has no birth dates.
- **The draft history** lists every pick. A pick from before the NBA numbered them overall has 0.
- **The draft combine** of one year gives the wingspans measured there.
- **A team's roster** and **a player's details** give a birth date, and are the only word on a player
  who signed after the last player index. A roster also says who was on the team when it was fetched.
- **A season's totals** have one row for each player who played in it.

Nothing here opens a file or the database. Each reader takes a file's content and gives back plain
values, and the loader decides which file's word counts.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

from swish.parsers.errors import ParserError
from swish.parsers.sources.schedule import season_year

PARSER = "reference"

SOURCE = "nba_stats"
PLAYERS = "playerindex"
DRAFT = "drafthistory"
COMBINE = "draftcombinestats"
ROSTER = "commonteamroster"
DETAILS = "commonplayerinfo"
TOTALS = "leaguedashplayerstats"
FILES = tuple((SOURCE, endpoint) for endpoint in (PLAYERS, DRAFT, COMBINE, ROSTER, DETAILS, TOTALS))

_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_POSITION_LETTERS = {"guard": "G", "forward": "F", "center": "C"}

# The season totals kept, under their usual short names, and the column each comes from.
TOTAL_COLUMNS = {
    "fgm": "FGM",
    "fga": "FGA",
    "fg3m": "FG3M",
    "fg3a": "FG3A",
    "ftm": "FTM",
    "fta": "FTA",
    "oreb": "OREB",
    "dreb": "DREB",
    "ast": "AST",
    "tov": "TOV",
    "stl": "STL",
    "blk": "BLK",
    "pf": "PF",
    "pfd": "PFD",
    "pts": "PTS",
    "plus_minus": "PLUS_MINUS",
}


@dataclass(frozen=True)
class PlayerFacts:
    """What one file says about one player. A field the file doesn't give is None."""

    player_id: int
    full_name: str | None = None
    birth_date: date | None = None
    height_in: int | None = None
    weight_lb: int | None = None
    position: str | None = None
    draft_year: int | None = None
    draft_round: int | None = None
    draft_pick: int | None = None
    first_season: int | None = None


@dataclass(frozen=True)
class Pick:
    """One player's place in a draft."""

    player_id: int
    year: int
    round: int | None
    # The overall pick. None where the NBA has none for the draft.
    pick: int | None


@dataclass(frozen=True)
class SeasonLine:
    """One player's totals for one regular season."""

    player_id: int
    age: float | None
    games: int
    minutes: float
    totals: dict[str, int | float | None]


def _table(
    content: bytes, name: str, needed: tuple[str, ...]
) -> tuple[dict[str, Any], Iterator[dict[str, Any]]]:
    """The request and the rows of one named table in a stats.nba.com file, each row keyed by column."""
    try:
        file = json.loads(content)
        [table] = [one for one in file["resultSets"] if one["name"] == name]
        headers, rows = list(table["headers"]), list(table["rowSet"])
        asked = file.get("parameters")
        # CommonPlayerInfo writes its request as a list of one-key tables.
        if isinstance(asked, list):
            asked = {key: value for one in asked for key, value in one.items()}
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ParserError(f"The file has no {name} table: {type(error).__name__}: {error}") from error
    missing = [column for column in needed if column not in headers]
    if missing:
        raise ParserError(f"The {name} table has no column named {', '.join(missing)}.")
    if any(not isinstance(row, list) or len(row) != len(headers) for row in rows):
        raise ParserError(f"The {name} table has a row that doesn't fit its {len(headers)} columns.")
    return asked or {}, (dict(zip(headers, row, strict=True)) for row in rows)


def _whole(value: Any) -> int | None:
    """A whole number, however the file writes it: 25, 25.0 or "25". None for anything else."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == int(value) else None
    text = str(value).strip()
    return int(text) if text.isdigit() else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _player_id(row: dict[str, Any], column: str, table: str) -> int:
    player_id = _whole(row[column])
    if player_id is None or player_id <= 0:
        raise ParserError(f"The {table} table has a row with {row[column]!r} as its player.")
    return player_id


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def height_inches(text: Any) -> int | None:
    """A height written as 6-10, in inches."""
    feet, dash, inches = str(text or "").strip().partition("-")
    return int(feet) * 12 + int(inches) if dash and feet.isdigit() and inches.isdigit() else None


def birth_date(text: Any) -> date | None:
    """A birth date as a roster writes it, MAR 03, 1998, or as a player's details do, 1998-03-03T00:00:00."""
    written = str(text or "").strip()
    try:
        if written[:4].isdigit():
            return date.fromisoformat(written[:10])
        month, day, year = written.replace(",", " ").split()
        return date(int(year), _MONTHS.index(month.upper()) + 1, int(day))
    except ValueError:
        return None


def position(text: Any) -> str | None:
    """A position in the index's letters, such as G-F, whether the file writes those or Guard-Forward."""
    written = _text(text)
    if written is None:
        return None
    return "-".join(
        _POSITION_LETTERS.get(part.strip().casefold(), part.strip()) for part in written.split("-")
    )


def _name(*parts: Any) -> str | None:
    return " ".join(str(part).strip() for part in parts if part not in (None, "")).strip() or None


def read_player_index(content: bytes) -> list[PlayerFacts]:
    """Every player in the index."""
    needed = (
        "PERSON_ID", "PLAYER_FIRST_NAME", "PLAYER_LAST_NAME", "POSITION", "HEIGHT", "WEIGHT",
        "DRAFT_YEAR", "DRAFT_ROUND", "DRAFT_NUMBER", "FROM_YEAR",
    )  # fmt: skip
    _, rows = _table(content, "PlayerIndex", needed)
    found = [
        PlayerFacts(
            player_id=_player_id(row, "PERSON_ID", "PlayerIndex"),
            full_name=_name(row["PLAYER_FIRST_NAME"], row["PLAYER_LAST_NAME"]),
            height_in=height_inches(row["HEIGHT"]),
            weight_lb=_whole(row["WEIGHT"]),
            position=position(row["POSITION"]),
            draft_year=_whole(row["DRAFT_YEAR"]),
            draft_round=_whole(row["DRAFT_ROUND"]),
            draft_pick=_whole(row["DRAFT_NUMBER"]),
            first_season=_whole(row["FROM_YEAR"]),
        )
        for row in rows
    ]
    if not found:
        raise ParserError("The player index lists no players.")
    return found


def read_draft_history(content: bytes) -> list[Pick]:
    """Every pick in the draft history."""
    _, rows = _table(content, "DraftHistory", ("PERSON_ID", "SEASON", "ROUND_NUMBER", "OVERALL_PICK"))
    found = []
    for row in rows:
        year = _whole(row["SEASON"])
        if year is None:
            raise ParserError(f"The draft history has a pick with {row['SEASON']!r} as its year.")
        found.append(
            Pick(
                player_id=_player_id(row, "PERSON_ID", "DraftHistory"),
                year=year,
                round=_whole(row["ROUND_NUMBER"]) or None,
                pick=_whole(row["OVERALL_PICK"]) or None,
            )
        )
    if not found:
        raise ParserError("The draft history lists no picks.")
    return found


# What the NBA puts for the ID of a player it never gave one: a prospect at a combine of the early
# 2000s who didn't go on to play.
NO_PLAYER_ID = -1


def read_combine(content: bytes) -> tuple[int, dict[int, float]]:
    """The year of one draft combine, and the wingspan in inches of each player measured there. A
    player the NBA never gave an ID is left out, as he is nobody ``ref.players`` could hold."""
    asked, rows = _table(content, "DraftCombineStats", ("PLAYER_ID", "WINGSPAN"))
    year = season_year(asked.get("SeasonYear"))
    spans = {}
    for row in rows:
        span = _number(row["WINGSPAN"])
        if span is not None and span > 0 and _whole(row["PLAYER_ID"]) != NO_PLAYER_ID:
            spans[_player_id(row, "PLAYER_ID", "DraftCombineStats")] = span
    return year, spans


def read_roster(content: bytes) -> list[PlayerFacts]:
    """The players on one team's roster. A roster of a team between seasons can be empty."""
    needed = ("PLAYER_ID", "PLAYER", "POSITION", "HEIGHT", "WEIGHT", "BIRTH_DATE")
    _, rows = _table(content, "CommonTeamRoster", needed)
    return [
        PlayerFacts(
            player_id=_player_id(row, "PLAYER_ID", "CommonTeamRoster"),
            full_name=_text(row["PLAYER"]),
            birth_date=birth_date(row["BIRTH_DATE"]),
            height_in=height_inches(row["HEIGHT"]),
            weight_lb=_whole(row["WEIGHT"]),
            position=position(row["POSITION"]),
        )
        for row in rows
    ]


def read_roster_list(content: bytes) -> tuple[int, list[int]]:
    """The team one roster is of, and the players on it. A roster with no players, as of a team between
    seasons, says its team only in the request it answers."""
    asked, rows = _table(content, "CommonTeamRoster", ("TeamID", "PLAYER_ID"))
    teams: set[int | None] = set()
    players: set[int] = set()
    for row in rows:
        teams.add(_whole(row["TeamID"]))
        players.add(_player_id(row, "PLAYER_ID", "CommonTeamRoster"))
    if not players:
        teams = {_whole(asked.get("TeamID"))}
    if len(teams) != 1 or None in teams:
        raise ParserError(f"The roster names {len(teams - {None})} teams, and should name one.")
    [team_id] = teams
    assert team_id is not None
    return team_id, sorted(players)


# The kinds of coach who are in charge of a team's games. An assistant or an associate head coach isn't.
_IN_CHARGE = frozenset({"Head Coach", "Interim Head Coach"})


def read_head_coaches(content: bytes) -> list[str]:
    """The head coach one roster names, interim or not. A team between two coaches can have none, and the
    NBA can name two while it changes them over."""
    _, rows = _table(content, "Coaches", ("COACH_NAME", "COACH_TYPE"))
    return sorted(str(row["COACH_NAME"]) for row in rows if row["COACH_TYPE"] in _IN_CHARGE)


def read_player_details(content: bytes) -> PlayerFacts:
    """One player's details."""
    needed = (
        "PERSON_ID", "DISPLAY_FIRST_LAST", "BIRTHDATE", "HEIGHT", "WEIGHT", "POSITION", "FROM_YEAR",
        "DRAFT_YEAR", "DRAFT_ROUND", "DRAFT_NUMBER",
    )  # fmt: skip
    _, rows = _table(content, "CommonPlayerInfo", needed)
    found = list(rows)
    if len(found) != 1:
        raise ParserError(f"The file describes {len(found)} players, and should describe one.")
    [row] = found
    return PlayerFacts(
        player_id=_player_id(row, "PERSON_ID", "CommonPlayerInfo"),
        full_name=_text(row["DISPLAY_FIRST_LAST"]),
        birth_date=birth_date(row["BIRTHDATE"]),
        height_in=height_inches(row["HEIGHT"]),
        weight_lb=_whole(row["WEIGHT"]),
        position=position(row["POSITION"]),
        # An undrafted player has the word Undrafted in all three.
        draft_year=_whole(row["DRAFT_YEAR"]),
        draft_round=_whole(row["DRAFT_ROUND"]),
        draft_pick=_whole(row["DRAFT_NUMBER"]),
        first_season=_whole(row["FROM_YEAR"]),
    )


def read_season_totals(content: bytes) -> tuple[int, list[SeasonLine]]:
    """The starting year of one season, and the regular-season totals of each player who played in it."""
    needed = ("PLAYER_ID", "AGE", "GP", "MIN", *TOTAL_COLUMNS.values())
    asked, rows = _table(content, "LeagueDashPlayerStats", needed)
    if asked.get("PerMode") != "Totals" or asked.get("SeasonType") != "Regular Season":
        raise ParserError(
            f"The file holds {asked.get('PerMode')!r} for {asked.get('SeasonType')!r}, "
            "and should hold totals for the regular season."
        )
    season = season_year(asked.get("Season"))
    lines = []
    seen: set[int] = set()
    for row in rows:
        player_id = _player_id(row, "PLAYER_ID", "LeagueDashPlayerStats")
        games, minutes = _whole(row["GP"]), _number(row["MIN"])
        if games is None or minutes is None or player_id in seen:
            raise ParserError(f"The season totals have a bad or doubled row for player {player_id}.")
        seen.add(player_id)
        totals: dict[str, int | float | None] = {}
        for name, column in TOTAL_COLUMNS.items():
            value = _number(row[column])
            totals[name] = int(value) if value is not None and value == int(value) else value
        lines.append(SeasonLine(player_id, _number(row["AGE"]), games, minutes, totals))
    return season, lines
