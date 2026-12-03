"""The schedule parser: one season's schedule file, as the games it lists.

The file is the NBA's ScheduleLeagueV2, the same from stats.nba.com for a past season and from the
NBA's own site for the one being played. It lists every game of the season with its teams, its date,
its tip time, its arena and, once played, its score.

What becomes a game here:

- **Kept:** preseason, regular season, the Cup final, the play-in and the playoffs. The third digit of
  the NBA's game ID says which. A kind of game not seen before is kept under that digit and reported.
- **Left out and counted:** All-Star games, a game against a team from outside the NBA, as in the
  preseason, and a game whose teams aren't set yet, such as a Cup knockout game before the groups end.

Nothing here opens a file or the database. ``read_schedule`` takes the file's content, and the loader
finds each arena and writes the rows.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames

PARSER = "schedule"

# The archive's schedule files: the season being played, and a past season.
FILES = (("nba_live", "scheduleleaguev2"), ("nba_stats", "scheduleleaguev2"))

# The third digit of a game ID.
SEASON_TYPES = {"1": "preseason", "2": "regular", "4": "playoffs", "5": "play_in", "6": "cup_final"}
_ALL_STAR = "3"
CUP_FINAL = "cup_final"
PRESEASON = "preseason"
REGULAR = "regular"

# The schedule's game status.
STATUSES = {1: "scheduled", 2: "in_progress", 3: "final"}
POSTPONED = "postponed"
FINAL = "final"
# The values of the postponed flag that mean the game is on. Y means it is off.
_NOT_POSTPONED = frozenset({"", "A", "N"})

# Why a listed game is left out.
ALL_STAR = "All-Star games"
OUTSIDE_TEAM = "games against a team from outside the NBA"
TEAMS_NOT_SET = "games whose teams aren't set yet"

# A game's fields with no column of their own, which are kept as they arrived. The broadcasters and the
# points leaders are left out: they are long, and nothing here is about them.
_KEPT = (
    "gameCode",
    "gameStatusText",
    "gameSequence",
    "weekNumber",
    "gameLabel",
    "gameSubLabel",
    "gameSubtype",
    "seriesText",
    "seriesGameNumber",
    "ifNecessary",
    "postponedStatus",
    "arenaName",
    "arenaCity",
    "arenaState",
)
_KEPT_OF_A_TEAM = ("wins", "losses", "seed")


@dataclass(frozen=True)
class ScheduledGame:
    """One game as the schedule lists it. The arena is still a name: the loader finds the building."""

    game_id: str
    season: int
    season_type: str
    is_cup: bool
    game_date: date
    # Empty while the NBA hasn't set a time.
    tip_at: datetime | None
    home_team_id: int
    away_team_id: int
    arena_name: str
    arena_city: str
    # The schedule's own flag, which only the seasons from 2024-25 fill in.
    listed_neutral: bool
    status: str
    home_score: int | None
    away_score: int | None
    extra: dict[str, Any]


@dataclass(frozen=True)
class Schedule:
    """What one schedule file holds."""

    # The starting year, such as 2025 for 2025-26.
    season: int
    games: list[ScheduledGame]
    # How many listed games were left out, by the reason.
    left_out: Counter[str] = field(default_factory=Counter)
    # Values the parser hasn't seen before. Each is stored as it arrived and listed here for a person.
    unknown: list[str] = field(default_factory=list)


def season_year(text: Any) -> int:
    """The starting year of a season written as 2025-26."""
    if (
        isinstance(text, str)
        and len(text) == 7
        and text[:4].isdigit()
        and text[4] == "-"
        and text[5:].isdigit()
    ):
        return int(text[:4])
    raise ParserError(f"{text!r} isn't a season, which is written as 2025-26.")


def _time(text: Any, what: str, game_id: str) -> datetime:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).replace(tzinfo=UTC)
    except ValueError:
        raise ParserError(f"Game {game_id} has {text!r} as its {what}, which isn't a time.") from None


def _team_id(team: Any, game_id: str, names: TeamNames) -> int | None:
    """The team's NBA ID, or None for a team from outside the NBA. 0 for a team that isn't set yet."""
    if not isinstance(team, dict):
        raise ParserError(f"Game {game_id} doesn't list its two teams.")
    team_id = team.get("teamId") or 0
    if not isinstance(team_id, int):
        raise ParserError(f"Game {game_id} has {team_id!r} as a team ID.")
    if team_id == 0:
        return 0
    if team_id not in names.team_ids:
        return None
    # The schedule gives the ID itself. Its names are held against the seed file, so that a name the
    # seed file lacks is found here and not in a source that gives only the name.
    full_name = f"{team.get('teamCity') or ''} {team.get('teamName') or ''}"
    for name in (team.get("teamTricode"), full_name, team.get("teamName"), team.get("teamSlug")):
        if not isinstance(name, str) or names.team_id(PARSER, name) != team_id:
            raise ParserError(
                f'Game {game_id} calls team {team_id} "{name}", which isn\'t one of its names in '
                "database/seeds/ref.team_names.csv. Add a line for it."
            )
    return team_id


def _score(team: dict[str, Any]) -> int | None:
    score = team.get("score")
    return score if isinstance(score, int) and not isinstance(score, bool) else None


def _game(listed: dict[str, Any], season: int, names: TeamNames, found: Schedule) -> ScheduledGame | None:
    game_id = listed.get("gameId")
    if not isinstance(game_id, str) or len(game_id) != 10 or not game_id.isdigit():
        raise ParserError(f"The schedule lists a game with {game_id!r} as its ID.")
    kind = game_id[2]
    if kind == _ALL_STAR:
        found.left_out[ALL_STAR] += 1
        return None
    home = _team_id(listed.get("homeTeam"), game_id, names)
    away = _team_id(listed.get("awayTeam"), game_id, names)
    if home is None or away is None:
        found.left_out[OUTSIDE_TEAM] += 1
        return None
    if home == 0 or away == 0:
        found.left_out[TEAMS_NOT_SET] += 1
        return None

    season_type = SEASON_TYPES.get(kind)
    if season_type is None:
        season_type = kind
        found.unknown.append(
            f"Game {game_id} is of a kind not seen before: the third digit of its ID is {kind}."
        )

    code = listed.get("gameStatus")
    text = str(listed.get("gameStatusText") or "")
    postponed = listed.get("postponedStatus") or ""
    if postponed == "Y" or text.strip().upper() in {"PPD", "POSTPONED"}:
        status = POSTPONED
    else:
        status = STATUSES.get(code, str(code)) if isinstance(code, int) else str(code)
        if status not in STATUSES.values():
            found.unknown.append(f"Game {game_id} has a status not seen before: {code!r}, {text!r}.")
    if postponed != "Y" and postponed not in _NOT_POSTPONED:
        found.unknown.append(f"Game {game_id} has a postponed flag not seen before: {postponed!r}.")

    # The schedule writes Eastern dates and times with a Z, and midnight where it has no time yet.
    eastern = _time(listed.get("gameDateTimeEst"), "Eastern date and time", game_id)
    day = _time(listed.get("gameDateEst"), "Eastern date", game_id).date()
    has_a_time = (eastern.hour, eastern.minute) != (0, 0) and text.strip().upper() != "TBD"
    tip_at = _time(listed.get("gameDateTimeUTC"), "tip time", game_id) if has_a_time else None

    subtype = str(listed.get("gameSubtype") or "")
    extra: dict[str, Any] = {name: listed[name] for name in _KEPT if listed.get(name) not in (None, "")}
    for side in ("homeTeam", "awayTeam"):
        kept = {name: listed[side][name] for name in _KEPT_OF_A_TEAM if listed[side].get(name) is not None}
        if kept:
            extra[side] = kept
    final = status == FINAL
    return ScheduledGame(
        game_id=game_id,
        season=season,
        season_type=season_type,
        is_cup=season_type == CUP_FINAL or subtype.startswith("in-season"),
        game_date=day,
        tip_at=tip_at,
        home_team_id=home,
        away_team_id=away,
        arena_name=str(listed.get("arenaName") or "").strip(),
        arena_city=str(listed.get("arenaCity") or "").strip(),
        listed_neutral=listed.get("isNeutral") is True,
        status=status,
        home_score=_score(listed["homeTeam"]) if final else None,
        away_score=_score(listed["awayTeam"]) if final else None,
        extra=extra,
    )


def read_schedule(content: bytes, names: TeamNames) -> Schedule:
    """Read one schedule file. Raises ParserError, saying what is wrong, if it isn't a season's schedule
    or names a team in a way the seed file doesn't know."""
    try:
        league = json.loads(content)["leagueSchedule"]
        season = season_year(league["seasonYear"])
        days = league["gameDates"]
        listed = [game for day in days for game in day["games"]]
    except (ValueError, KeyError, TypeError) as error:
        raise ParserError(f"The file isn't a season's schedule: {type(error).__name__}: {error}") from error
    found = Schedule(season=season, games=[])
    seen: set[str] = set()
    for one in listed:
        game = _game(one, season, names, found)
        if game is None:
            continue
        if game.game_id in seen:
            raise ParserError(f"The schedule lists game {game.game_id} twice.")
        seen.add(game.game_id)
        found.games.append(game)
    if not found.games:
        raise ParserError(f"The schedule of {league['seasonYear']} lists no game between two NBA teams.")
    return found
