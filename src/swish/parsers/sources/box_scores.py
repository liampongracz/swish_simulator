"""The box score parser: what each of a finished game's box scores says.

A game has five box scores from stats.nba.com, and sometimes a sixth file from the NBA's live feed:

- **The traditional box score** has a line for every player who dressed and a line for each team. It
  is the game's official count, and everything else is held against it.
- **The tracking and hustle box scores** have the camera's and the charters' statistics for each
  player: touches, passes and distance, and deflections, box-outs and contested shots.
- **The matchup box score** says how long each player guarded each opponent and what the opponent did
  in that time.
- **The summary** has the officials, the players who were inactive, the score by period, the arena,
  the attendance and how long the game took.
- **The live box score** holds the summary's facts too. The collectors fetch it for a game whose
  summary the NBA never filled in, or filled in with no duration.

Nothing here opens a file or the database. Each reader takes a file's content and gives back plain
values, and the loader decides what is written.
"""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from swish.parsers.errors import ParserError

PARSER = "box_scores"

SOURCE = "nba_stats"
LIVE_SOURCE = "nba_live"
TRADITIONAL = "boxscoretraditionalv3"
TRACKING = "boxscoreplayertrackv3"
HUSTLE = "boxscorehustlev2"
MATCHUPS = "boxscorematchupsv3"
SUMMARY = "boxscoresummaryv3"
LIVE_BOX_SCORE = "boxscore"
FILES = (
    (SOURCE, TRADITIONAL),
    (SOURCE, TRACKING),
    (SOURCE, HUSTLE),
    (SOURCE, MATCHUPS),
    (SOURCE, SUMMARY),
    (LIVE_SOURCE, LIVE_BOX_SCORE),
)

# A player's status in a game.
PLAYED = "played"
DID_NOT_PLAY = "dnp_coach"
INACTIVE = "inactive"
NOT_WITH_TEAM = "not_with_team"

# The counts of a box score line, under their usual short names, and the field each comes from.
COUNTS = {
    "points": "points",
    "fgm": "fieldGoalsMade",
    "fga": "fieldGoalsAttempted",
    "fg3m": "threePointersMade",
    "fg3a": "threePointersAttempted",
    "ftm": "freeThrowsMade",
    "fta": "freeThrowsAttempted",
    "oreb": "reboundsOffensive",
    "dreb": "reboundsDefensive",
    "ast": "assists",
    "stl": "steals",
    "blk": "blocks",
    "tov": "turnovers",
    "pf": "foulsPersonal",
}

# The matchup counts that have a column, and the field each comes from.
MATCHUP_COUNTS = {
    "points": "playerPoints",
    "fgm": "matchupFieldGoalsMade",
    "fga": "matchupFieldGoalsAttempted",
    "fg3m": "matchupThreePointersMade",
    "fg3a": "matchupThreePointersAttempted",
    "ast": "matchupAssists",
    "tov": "matchupTurnovers",
}
_MATCHUP_TIMES = ("matchupMinutes", "matchupMinutesSort", "partialPossessions")

# The two groups of statistics in core.player_game_stats, and the fields of each that are left out
# because the traditional box score already has them.
TRACKING_GROUP = "tracking"
HUSTLE_GROUP = "hustle"
_LEFT_OUT = {TRACKING_GROUP: {"minutes", "assists"}, HUSTLE_GROUP: {"minutes", "points"}}
# The least all of a game's players have between them in a whole game, for the parts of the tracking box
# score that can be missing while the rest is there. The audit in ``swish.collectors`` has the same
# numbers, with what they rest on, and lists a file that falls short of one as flawed.
LEAST_TRACKED = {
    "contested_field_goals_attempted": 30,
    "uncontested_field_goals_attempted": 45,
    "defended_at_rim_field_goals_attempted": 12,
    "rebound_chances_total": 50,
    "speed": 30,
}
# What is measured together, so when one of them falls short none of them can be used. Every shot is either
# contested or not: when none was seen to be contested, all of them are counted as uncontested.
_MEASURED_TOGETHER = (
    frozenset(
        {
            "contested_field_goals_made",
            "contested_field_goals_attempted",
            "uncontested_field_goals_made",
            "uncontested_field_goals_attempted",
        }
    ),
    frozenset({"defended_at_rim_field_goals_made", "defended_at_rim_field_goals_attempted"}),
    frozenset({"rebound_chances_offensive", "rebound_chances_defensive", "rebound_chances_total"}),
    frozenset({"speed"}),
)
# A share that the made and attempted counts beside it give.
_SHARE = "Percentage"

REGULATION_SECONDS = 2880
OVERTIME_SECONDS = 300
# How far a team's player minutes may be from five players for the whole game, in seconds. Each
# player's time is rounded to the second.
_MINUTES_SLACK = 60

_SIDES = (("awayTeam", "away", False), ("homeTeam", "home", True))
_WORD_START = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[a-zA-Z])(?=\d)")


@contextmanager
def _reading(what: str) -> Iterator[None]:
    """Turn a missing or misshapen field into an error that names the file."""
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        raise ParserError(
            f"The {what} isn't laid out as expected: {type(error).__name__}: {error}."
        ) from None


def _game(content: bytes, key: str, what: str) -> dict[str, Any]:
    try:
        game = json.loads(content)[key]
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ParserError(f"The {what} is not valid JSON.") from None
    except (KeyError, TypeError):
        raise ParserError(f'The {what} has no "{key}" part.') from None
    if not isinstance(game, dict) or not game.get("gameId"):
        raise ParserError(f"The {what} doesn't say which game it is for.")
    return game


def stat_name(field_name: str) -> str:
    """A file's field name as a statistic's name: contestedShots3pt becomes contested_shots_3pt."""
    return _WORD_START.sub("_", field_name).lower()


def clock_seconds(written: Any) -> float | None:
    """A length of time as the NBA writes it, "39:21" or "PT39M21.00S", in seconds. None when blank."""
    text = str(written or "").strip()
    if not text:
        return None
    if text.startswith("PT"):
        minutes, _, rest = text[2:].partition("M")
        return float(minutes or 0) * 60 + float(rest.rstrip("S") or 0)
    minutes, _, seconds = text.partition(":")
    return float(minutes or 0) * 60 + float(seconds or 0)


def _whole(value: Any) -> int | None:
    """A whole number, however it is written: 5, 5.0 or "33  ". None when blank or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip())
    except ValueError:
        return None
    return int(number) if number == int(number) else None


# The traditional box score.


@dataclass(frozen=True)
class PlayerLine:
    """One player's line. The counts and the time are None for a player who didn't play."""

    player_id: int
    team_id: int
    is_starter: bool
    status: str
    # The NBA's own words for why he didn't play.
    status_reason: str | None = None
    seconds: int | None = None
    counts: dict[str, int] | None = None
    plus_minus: int | None = None

    @property
    def played(self) -> bool:
        return self.status == PLAYED


@dataclass(frozen=True)
class TeamLine:
    team_id: int
    is_home: bool
    counts: dict[str, int]
    # The team's minutes as the file gives them, which a few files have wrong.
    seconds: int | None
    players: tuple[PlayerLine, ...]

    @property
    def side(self) -> str:
        return "home" if self.is_home else "away"

    @property
    def player_seconds(self) -> int:
        return sum(player.seconds or 0 for player in self.players)


@dataclass(frozen=True)
class BoxScore:
    """The traditional box score of one game."""

    game_id: str
    away: TeamLine
    home: TeamLine
    # Statuses the parser has not seen before, kept as they arrived.
    unknown: tuple[str, ...] = ()

    @property
    def teams(self) -> tuple[TeamLine, TeamLine]:
        return self.away, self.home

    @property
    def players(self) -> tuple[PlayerLine, ...]:
        return (*self.away.players, *self.home.players)

    @property
    def periods(self) -> int | None:
        """The number of periods played, from the away team's minutes: 4, and one more for each
        overtime. None when the minutes don't come to five players for a whole game."""
        found = {_periods(team.player_seconds) for team in self.teams}
        return found.pop() if len(found) == 1 else None

    @property
    def game_seconds(self) -> int | None:
        periods = self.periods
        return None if periods is None else REGULATION_SECONDS + (periods - 4) * OVERTIME_SECONDS

    def problems(self) -> list[str]:
        """Where the player lines don't add up to the team lines, or a player is on both teams. Empty when
        nothing is wrong."""
        both = {player.player_id for player in self.away.players} & {
            player.player_id for player in self.home.players
        }
        found = [f"player {player_id} is on both teams" for player_id in sorted(both)]
        for team in self.teams:
            for name in COUNTS:
                added = sum(player.counts[name] for player in team.players if player.counts)
                if team.counts[name] != added:
                    found.append(
                        f"the {team.side} team's {name} is {team.counts[name]}, and its players' add up "
                        f"to {added}"
                    )
            if len([player for player in team.players if player.is_starter]) != 5:
                found.append(f"the {team.side} team doesn't have five starters")
            if _periods(team.player_seconds) is None:
                found.append(
                    f"the {team.side} team's players' minutes add up to "
                    f"{team.player_seconds / 60:.1f}, which isn't five players for a whole game"
                )
        if not found and self.periods is None:
            found.append("the two teams' minutes give different numbers of periods")
        return found


def _periods(player_seconds: int) -> int | None:
    game_seconds = player_seconds / 5
    overtimes = round((game_seconds - REGULATION_SECONDS) / OVERTIME_SECONDS)
    fits = abs(game_seconds - REGULATION_SECONDS - overtimes * OVERTIME_SECONDS) <= _MINUTES_SLACK / 5
    return 4 + overtimes if overtimes >= 0 and fits else None


def _status(comment: str, seconds: float | None) -> tuple[str, str | None, bool]:
    """A player's status and its reason from the box score's comment, and whether the status is one
    the parser knows."""
    reason = comment or None
    if seconds:
        return PLAYED, reason, True
    if not comment:
        # No comment and a time, even 0:00, is a player who came on. No comment and no time is one
        # who dressed and never did, as when he is ejected from the bench.
        return (PLAYED if seconds is not None else DID_NOT_PLAY), None, True
    start = comment.upper()
    if start.startswith("DNP"):
        return DID_NOT_PLAY, reason, True
    if start.startswith(("DND", "INACTIVE")):
        return INACTIVE, reason, True
    if start.startswith("NWT"):
        return NOT_WITH_TEAM, reason, True
    return comment, reason, False


def _counts(statistics: dict[str, Any]) -> dict[str, int]:
    counts = {}
    for name, key in COUNTS.items():
        value = _whole(statistics[key])
        if value is None:
            raise ValueError(f"{key} is {statistics[key]!r}")
        counts[name] = value
    return counts


def read_box_score(content: bytes) -> BoxScore:
    """The player and team lines of a traditional box score."""
    what = "traditional box score"
    game = _game(content, "boxScoreTraditional", what)
    unknown: list[str] = []
    teams = []
    with _reading(what):
        for key, _, is_home in _SIDES:
            team = game[key]
            team_id = int(team["teamId"])
            players = []
            for player in team["players"]:
                statistics = player["statistics"]
                seconds = clock_seconds(statistics.get("minutes"))
                comment = str(player.get("comment") or "").strip()
                status, reason, known = _status(comment, seconds)
                if not known and status not in unknown:
                    unknown.append(status)
                did_play = status == PLAYED
                players.append(
                    PlayerLine(
                        player_id=int(player["personId"]),
                        team_id=team_id,
                        is_starter=bool(str(player.get("position") or "").strip()),
                        status=status,
                        status_reason=reason,
                        seconds=round(seconds or 0) if did_play else None,
                        counts=_counts(statistics) if did_play else None,
                        plus_minus=_whole(statistics.get("plusMinusPoints")) if did_play else None,
                    )
                )
            if len({player.player_id for player in players}) != len(players):
                raise ValueError(f"team {team_id} lists a player twice")
            team_seconds = clock_seconds(team["statistics"].get("minutes"))
            teams.append(
                TeamLine(
                    team_id=team_id,
                    is_home=is_home,
                    counts=_counts(team["statistics"]),
                    seconds=None if team_seconds is None else round(team_seconds),
                    players=tuple(players),
                )
            )
    away, home = teams
    if not away.players or not home.players or away.team_id == home.team_id:
        raise ParserError(f"The {what} doesn't list two teams with players.")
    return BoxScore(str(game["gameId"]), away, home, tuple(unknown))


# The tracking and hustle box scores.


@dataclass(frozen=True)
class PlayerStats:
    """One box score's statistics for each player it has a time for."""

    game_id: str
    group: str
    # Each player's statistics by name.
    players: dict[int, dict[str, float]]

    def always_zero(self) -> set[str]:
        """The statistics that are zero for every player."""
        names = {name for stats in self.players.values() for name in stats}
        return {name for name in names if not any(stats.get(name) for stats in self.players.values())}

    def not_measured(self) -> set[str]:
        """In a file that is known to have a part wrong, the statistics that weren't measured: the ones
        that are zero for every player, and the ones a whole game has far more of."""
        names = self.always_zero()
        if self.group != TRACKING_GROUP:
            return names
        short = {
            name
            for name, least in LEAST_TRACKED.items()
            if sum(stats.get(name, 0.0) for stats in self.players.values()) < least
        }
        for together in _MEASURED_TOGETHER:
            if together & short:
                names |= together
        return names


def _read_stats(content: bytes, key: str, group: str, what: str) -> PlayerStats:
    game = _game(content, key, what)
    players: dict[int, dict[str, float]] = {}
    with _reading(what):
        for side, _, _ in _SIDES:
            for player in game[side]["players"]:
                statistics = player["statistics"]
                if not clock_seconds(statistics.get("minutes")):
                    continue
                players[int(player["personId"])] = {
                    stat_name(name): float(value)
                    for name, value in statistics.items()
                    if name not in _LEFT_OUT[group]
                    and not name.endswith(_SHARE)
                    and isinstance(value, int | float)
                    and not isinstance(value, bool)
                }
    return PlayerStats(str(game["gameId"]), group, players)


def read_tracking(content: bytes) -> PlayerStats:
    """Each player's camera-tracking statistics."""
    return _read_stats(content, "boxScorePlayerTrack", TRACKING_GROUP, "tracking box score")


def read_hustle(content: bytes) -> PlayerStats:
    """Each player's hustle statistics."""
    return _read_stats(content, "boxScoreHustle", HUSTLE_GROUP, "hustle box score")


# The matchup box score.


@dataclass(frozen=True)
class Matchup:
    """What one player did on offense while one opponent guarded him."""

    off_player_id: int
    def_player_id: int
    seconds: float | None
    partial_possessions: float | None
    counts: dict[str, int | None]
    # The file's other fields that aren't zero, under statistic names.
    extra: dict[str, int | float]


def read_matchups(content: bytes) -> tuple[str, list[Matchup]]:
    """The game, and every pairing of an offensive player and his defender."""
    what = "matchup box score"
    game = _game(content, "boxScoreMatchups", what)
    found: dict[tuple[int, int], Matchup] = {}
    with _reading(what):
        for side, _, _ in _SIDES:
            for player in game[side]["players"]:
                for matchup in player.get("matchups") or []:
                    statistics = matchup["statistics"]
                    pair = (int(player["personId"]), int(matchup["personId"]))
                    if pair in found:
                        raise ValueError(f"players {pair[0]} and {pair[1]} are paired twice")
                    seconds = statistics.get("matchupMinutesSort")
                    if not isinstance(seconds, int | float):
                        seconds = clock_seconds(statistics.get("matchupMinutes"))
                    possessions = statistics.get("partialPossessions")
                    found[pair] = Matchup(
                        off_player_id=pair[0],
                        def_player_id=pair[1],
                        seconds=None if seconds is None else float(seconds),
                        partial_possessions=None if possessions is None else float(possessions),
                        counts={name: _whole(statistics.get(key)) for name, key in MATCHUP_COUNTS.items()},
                        extra={
                            stat_name(name): int(value) if value == int(value) else float(value)
                            for name, value in statistics.items()
                            if name not in MATCHUP_COUNTS.values()
                            and name not in _MATCHUP_TIMES
                            and not name.endswith(_SHARE)
                            and isinstance(value, int | float)
                            and not isinstance(value, bool)
                            and value
                        },
                    )
    return str(game["gameId"]), list(found.values())


# The summary, and the live box score that stands in for it.


@dataclass(frozen=True)
class Official:
    official_id: int
    full_name: str
    jersey_num: int | None


@dataclass(frozen=True)
class Inactive:
    """A player on a team's list who wasn't in uniform."""

    player_id: int
    team_id: int
    reason: str | None = None


@dataclass(frozen=True)
class TeamFacts:
    """What a summary says of one team."""

    team_id: int
    score: int | None
    # Points in each period, in order.
    period_points: tuple[int, ...]
    # Rebounds and turnovers charged to the team and to no player.
    team_rebounds: int | None = None
    team_turnovers: int | None = None


@dataclass(frozen=True)
class GameFacts:
    """What a summary or a live box score says of a game."""

    game_id: str
    away: TeamFacts
    home: TeamFacts
    # The NBA's ID for the arena under the name it had that night.
    arena_id: int | None
    arena_name: str | None
    attendance: int | None
    # How long the game took, in minutes of real time.
    duration_minutes: int | None
    officials: tuple[Official, ...]
    inactives: tuple[Inactive, ...] = field(default=())

    @property
    def teams(self) -> tuple[TeamFacts, TeamFacts]:
        return self.away, self.home


def _officials(listed: Any) -> tuple[Official, ...]:
    found = {}
    for official in listed or []:
        name = str(official.get("name") or "").strip() or " ".join(
            str(official.get(key) or "").strip() for key in ("firstName", "familyName")
        )
        found[int(official["personId"])] = Official(
            int(official["personId"]), name.strip(), _whole(official.get("jerseyNum"))
        )
    return tuple(found.values())


def _period_points(team: dict[str, Any]) -> tuple[int, ...]:
    periods = sorted(team.get("periods") or [], key=lambda period: int(period["period"]))
    return tuple(int(period["score"] or 0) for period in periods)


def read_summary(content: bytes) -> GameFacts:
    """The officials, the inactive players, the score by period and the game's own facts."""
    what = "summary box score"
    game = _game(content, "boxScoreSummary", what)
    teams = []
    inactives = []
    with _reading(what):
        for key, _, _ in _SIDES:
            team = game[key]
            team_id = int(team["teamId"])
            charts = ((game.get("postgameCharts") or {}).get(key) or {}).get("statistics") or {}
            teams.append(
                TeamFacts(
                    team_id=team_id,
                    score=_whole(team.get("score")),
                    period_points=_period_points(team),
                    team_rebounds=_whole(charts.get("reboundsTeam")),
                    team_turnovers=_whole(charts.get("turnoversTeam")),
                )
            )
            inactives += [
                Inactive(int(player["personId"]), team_id) for player in team.get("inactives") or []
            ]
        arena = game.get("arena") or {}
        duration = clock_seconds(game.get("duration"))
        facts = GameFacts(
            game_id=str(game["gameId"]),
            away=teams[0],
            home=teams[1],
            arena_id=_whole(arena.get("arenaId")) or None,
            arena_name=str(arena.get("arenaName") or "").strip() or None,
            attendance=_whole(game.get("attendance")) or None,
            # The summary writes hours and minutes, "2:21", which reads like minutes and seconds.
            duration_minutes=round(duration) if duration else None,
            officials=_officials(game.get("officials")),
            inactives=tuple(inactives),
        )
    return facts


def read_live_box_score(content: bytes) -> GameFacts:
    """The same facts from the live feed's box score, which says why each inactive player was out."""
    what = "live box score"
    game = _game(content, "game", what)
    teams = []
    inactives = []
    with _reading(what):
        for key, _, _ in _SIDES:
            team = game[key]
            team_id = int(team["teamId"])
            statistics = team.get("statistics") or {}
            teams.append(
                TeamFacts(
                    team_id=team_id,
                    score=_whole(team.get("score")),
                    period_points=_period_points(team),
                    team_rebounds=_whole(statistics.get("reboundsTeam")),
                    team_turnovers=_whole(statistics.get("turnoversTeam")),
                )
            )
            for player in team.get("players") or []:
                if str(player.get("status") or "").upper() != "INACTIVE":
                    continue
                words = (player.get("notPlayingReason"), player.get("notPlayingDescription"))
                reason = " - ".join(str(word).strip() for word in words if word and str(word).strip())
                inactives.append(Inactive(int(player["personId"]), team_id, reason or None))
        arena = game.get("arena") or {}
        facts = GameFacts(
            game_id=str(game["gameId"]),
            away=teams[0],
            home=teams[1],
            arena_id=_whole(arena.get("arenaId")) or None,
            arena_name=str(arena.get("arenaName") or "").strip() or None,
            attendance=_whole(game.get("attendance")) or None,
            # The live feed writes whole minutes.
            duration_minutes=_whole(game.get("duration")) or None,
            officials=_officials(game.get("officials")),
            inactives=tuple(inactives),
        )
    return facts
