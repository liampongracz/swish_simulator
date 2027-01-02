"""The reference collector: who is on each team, who coaches it, and what is known of every player.

Six kinds of file, all from stats.nba.com:

- **Team rosters** (CommonTeamRoster), one call for a team and a season. The answer lists the players
  with their height, weight, birth date, position and experience, and the coaching staff.
- **Season totals** (LeagueDashPlayerStats), one call for a season: one row for each player who played.
- **The draft combine** (DraftCombineStats), one call for a season: wingspan, reach and the rest.
- **The draft history** (DraftHistory), one call for every pick since 1947.
- **The player index** (PlayerIndex with its history), one call for every player there has been, with
  position, height, weight, draft slot and first and last year. It has no birth dates.
- **Player details** (CommonPlayerInfo), one call for a player. Only the backfill asks for these, for
  the players no saved roster lists, since a roster is the only other file with a birth date.

What a roster is worth depends on when it is asked for. The probe in ``scripts/probe_r1`` found that a
past season's roster is the roster at the season's end: a player traded in February is only on the team
he finished with, and one who was waived is on none. Its coaches are a later staff still, so they can't
be trusted for a past season. So:

- **Live**, the 30 rosters of the current season are fetched every morning by the daily run, and every
  answer is saved. A signing, a trade or a new coach is then dated by the first morning it shows up.
- **Once a week**, on the day set in config/collectors.toml, the day's plan also holds the player
  index, the draft history, the season's combine and, once the season has begun, its totals.
- **The past** is fetched once, by ``swish collect backfill reference``. Its rosters give player
  details, not who was on a team on a given night: that comes from the box scores.

The NBA has not been seen between two seasons yet. From July on the files are asked for the season
that is about to start, and a roster that comes back with no players is turned down and asked for again
by the next run.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from nba_api.stats.endpoints.commonplayerinfo import CommonPlayerInfo
from nba_api.stats.endpoints.commonteamroster import CommonTeamRoster
from nba_api.stats.endpoints.draftcombinestats import DraftCombineStats
from nba_api.stats.endpoints.drafthistory import DraftHistory
from nba_api.stats.endpoints.leaguedashplayerstats import LeagueDashPlayerStats
from nba_api.stats.endpoints.playerindex import PlayerIndex
from nba_api.stats.static import teams as static_teams

from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Check, Job, Request
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba, schedule
from swish.collectors.sources.schedule import Schedule
from swish.common import ReferenceSettings
from swish.common.settings import WEEKDAYS

# The name a plan file gives this collector.
COLLECTOR = "reference"

ROSTER = "commonteamroster"
TOTALS = "leaguedashplayerstats"
COMBINE = "draftcombinestats"
DRAFT = "drafthistory"
PLAYERS = "playerindex"
DETAILS = "commonplayerinfo"

# What a person calls each kind of file, in the order the backfill fetches them.
NAMES = {
    PLAYERS: "player index",
    DRAFT: "draft history",
    TOTALS: "season totals",
    COMBINE: "draft combine",
    ROSTER: "team rosters",
    DETAILS: "player details",
}

# The 30 teams: each one's NBA ID, and the code a roster file is named for. A team has kept its ID
# through every move and change of name since 2010-11, so one list serves every season.
TEAMS: dict[str, str] = {
    str(team["id"]): str(team["abbreviation"])
    for team in sorted(static_teams.get_teams(), key=lambda team: str(team["abbreviation"]))
}

# The table of the answer that holds each kind of file's rows, and the column that names a player.
_TABLE = {
    ROSTER: ("CommonTeamRoster", "PLAYER_ID"),
    TOTALS: ("LeagueDashPlayerStats", "PLAYER_ID"),
    COMBINE: ("DraftCombineStats", "PLAYER_ID"),
    DRAFT: ("DraftHistory", "PERSON_ID"),
    PLAYERS: ("PlayerIndex", "PERSON_ID"),
    DETAILS: ("CommonPlayerInfo", "PERSON_ID"),
}
_COACHES = "Coaches"
# The fewest rows a whole file can have. In November 2026 the draft history held 8,434 picks and the
# player index 5,201 players. Asked without its history, the index answers with about 130.
_FEWEST = {DRAFT: 5000, PLAYERS: 3000}
# A finished season's totals list 450 to 570 players.
_FEWEST_IN_A_PAST_SEASON = 300

Rows = list[dict[str, Any]]


def tables(content: bytes) -> dict[str, Rows]:
    """The tables of a stats.nba.com answer, each as a list of rows by column name.

    Raises ValueError, with the reason, when the content isn't such an answer.
    """
    try:
        whole = json.loads(content)
    except ValueError:
        raise ValueError("it is not valid JSON") from None
    try:
        sets = whole["resultSets"] if "resultSets" in whole else whole["resultSet"]
        if isinstance(sets, dict):
            sets = [sets]
        return {
            str(each["name"]): [dict(zip(each["headers"], row, strict=True)) for row in each["rowSet"]]
            for each in sets
        }
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(
            f"it doesn't have the shape of a stats.nba.com answer ({type(error).__name__}: {error})"
        ) from None


def _parameter(content: bytes, name: str) -> str | None:
    """One of the parameters a stats.nba.com answer says it was asked with."""
    parameters = json.loads(content).get("parameters")
    return parameters.get(name) if isinstance(parameters, dict) else None


def players_in(endpoint: str, content: bytes) -> set[str]:
    """The NBA IDs of the players one saved file lists."""
    table, column = _TABLE[endpoint]
    return {str(row[column]) for row in tables(content).get(table, []) if row.get(column) is not None}


def check(endpoint: str, season: str | None = None, item: str | None = None, finished: bool = False) -> Check:
    """The check of one kind of file: the reason an answer is turned down, or None when it is good.

    ``item`` is the team of a roster or the player of a player's details, and ``finished`` says the
    file is a finished season's.
    """
    table, column = _TABLE[endpoint]
    year = season[:4] if season is not None else None

    def checked(content: bytes) -> str | None:
        try:
            found = tables(content)
        except ValueError as error:
            return str(error)
        if table not in found:
            return f"it has no {table} table"
        rows = found[table]
        if not rows:
            return "it lists no players"
        if any(row.get(column) is None for row in rows):
            return f"it has a row with no {column}"
        if endpoint == ROSTER:
            if _COACHES not in found:
                return f"it has no {_COACHES} table"
            others = sorted({str(row.get("TeamID")) for row in rows} - {str(item)})
            if others:
                return f"it is the roster of team {others[0]}, and {item} was asked for"
        if endpoint in (ROSTER, COMBINE):
            years = sorted({str(row.get("SEASON")) for row in rows} - {str(year)})
            if years:
                return f"it is for the season that starts in {years[0]}, and {season} was asked for"
        if endpoint == DETAILS and [str(row[column]) for row in rows] != [str(item)]:
            return f"it is not the details of player {item}"
        if endpoint == TOTALS:
            if not {"GP", "MIN"} <= set(rows[0]):
                return "its rows have no games or minutes"
            # Its rows don't say which season they are of. The answer repeats the one it was asked for.
            asked_for = _parameter(content, "Season")
            if asked_for != season:
                return f"it is for {asked_for or 'a season it does not name'}, and {season} was asked for"
        fewest = _FEWEST_IN_A_PAST_SEASON if endpoint == TOTALS and finished else _FEWEST.get(endpoint, 1)
        if len(rows) < fewest:
            return f"it lists {len(rows):,} players, and a whole file has {fewest:,} or more"
        return None

    return checked


def _request(endpoint: str, season: str | None, item: str | None) -> Request:
    """The request for one file. Every parameter nba_api knows is sent, the empty ones too, which is
    how the probe asked and was answered."""
    if endpoint == DRAFT:
        return nba.stats_request(DraftHistory, blanks=True)
    if endpoint in (DETAILS, ROSTER) and item is None:
        raise CollectorError(f"A {endpoint} file is for one team or player, and none was named.")
    if endpoint == DETAILS and item is not None:
        return nba.stats_request(CommonPlayerInfo, blanks=True, player_id=item)
    if season is None:
        raise CollectorError(f"A {endpoint} file is for a season, and none was named.")
    if endpoint == ROSTER and item is not None:
        if item not in TEAMS:
            raise CollectorError(f"{item} is not the ID of one of the 30 teams.")
        return nba.stats_request(CommonTeamRoster, blanks=True, team_id=item, season=season)
    if endpoint == TOTALS:
        return nba.stats_request(
            LeagueDashPlayerStats,
            blanks=True,
            season=season,
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )
    if endpoint == COMBINE:
        return nba.stats_request(DraftCombineStats, blanks=True, season_all_time=season)
    if endpoint == PLAYERS:
        return nba.stats_request(PlayerIndex, blanks=True, season=season, historical_nullable="1")
    raise CollectorError(f"The reference collector has no file called {endpoint}.")


def pull(
    endpoint: str,
    *,
    season: str | None = None,
    item: str | None = None,
    reason: str,
    due_at: datetime,
    slot_at: datetime | None = None,
    expires_at: datetime | None = None,
) -> PlannedPull:
    """One planned file. ``item`` is the team's ID for a roster and the player's for player details."""
    return PlannedPull(
        collector=COLLECTOR,
        source=nba.STATS_SOURCE,
        endpoint=endpoint,
        params=dict(_request(endpoint, season, item).params),
        season=season,
        item=item,
        # A roster file is named for its team and a player's details for the player. The rest are
        # named for their endpoint.
        label=TEAMS[item] if endpoint == ROSTER and item is not None else item,
        slot_at=slot_at,
        reason=reason,
        due_at=due_at,
        expires_at=expires_at,
    )


def what(asked: PlannedPull) -> str:
    """A planned file in a few words, such as ``LAL roster 2024-25`` or ``draft history``."""
    name = NAMES.get(asked.endpoint, asked.endpoint)
    if asked.endpoint == ROSTER:
        return f"{asked.label} roster {asked.season}"
    if asked.endpoint == DETAILS:
        return f"details of player {asked.item}"
    return f"{name} {asked.season}" if asked.season is not None else name


def job_for_pull(asked: PlannedPull) -> Job:
    """The job that fetches one planned file."""
    if asked.endpoint not in NAMES:
        raise CollectorError(f"The planned pull {asked.key} is not one of the reference files.")
    request = _request(asked.endpoint, asked.season, asked.item)
    long_after = asked.reason == "backfill"
    filed = replace(
        asked.archive_pull(),
        params=dict(request.params),
        url=request.url,
        # A file fetched long after the fact: its fetch time says nothing of when it was known.
        is_backfill=long_after,
    )
    return Job(filed, request, check(asked.endpoint, asked.season, asked.item, finished=long_after))


def begun(season: str, schedules: Iterable[Schedule]) -> bool:
    """Whether a season has a finished game on a saved schedule, so that its totals list someone."""
    return any(game.finished for each in schedules if each.season == season for game in each.games)


def planned(
    day: date,
    start: datetime,
    end: datetime,
    rules: ReferenceSettings,
    schedules: Sequence[Schedule],
    rosters: bool = True,
) -> list[PlannedPull]:
    """The reference files in the plan of the collecting day that runs from ``start`` to ``end``.

    The 30 rosters are in every day's plan. A roster can't be fetched as it stood on a past day, so
    each expires when its day ends, and ``rosters`` is off for a day that is already over: a plan that
    never had them gains nothing by listing 30 pulls that were missed. On the weekly day the plan also
    holds the files that change slowly, which stay due until they are fetched.
    """
    season = schedule.season_of(day, schedules)
    pulls: list[PlannedPull] = []
    if rosters:
        pulls += [
            pull(
                ROSTER,
                season=season,
                item=team_id,
                reason="scheduled",
                due_at=start,
                slot_at=start,
                expires_at=end,
            )
            for team_id in TEAMS
        ]
    if WEEKDAYS[day.weekday()] == rules.weekly_on:
        weekly = [(PLAYERS, season), (DRAFT, None), (COMBINE, season)]
        if begun(season, schedules):
            weekly.append((TOTALS, season))
        pulls += [
            pull(endpoint, season=its, reason="scheduled", due_at=start, slot_at=start)
            for endpoint, its in weekly
        ]
    return pulls


def seasons_between(first: str, last: str) -> list[str]:
    """Every season from ``first`` to ``last``, such as 2010-11 to 2025-26. Empty when ``last`` is the
    earlier one."""
    return [f"{year}-{(year + 1) % 100:02d}" for year in range(int(first[:4]), int(last[:4]) + 1)]


def before(season: str) -> str:
    """The season before one."""
    year = int(season[:4]) - 1
    return f"{year}-{(year + 1) % 100:02d}"


def past(
    rules: ReferenceSettings, current: str, now: datetime, only: Sequence[str] | None = None
) -> list[PlannedPull]:
    """The files the backfill fetches, in the order it fetches them: the player index and the draft
    history, then the season totals, the combine and the rosters of each season, newest season first.

    ``current`` is the season that is under way or about to start. Rosters and totals are fetched for
    the seasons before it, which are finished, and the combine for it too, since the combine is held
    before its season starts. ``only`` keeps the files of the seasons named.
    """

    def wanted(seasons: list[str]) -> list[str]:
        return [season for season in reversed(seasons) if only is None or season in only]

    def one(endpoint: str, season: str | None = None, item: str | None = None) -> PlannedPull:
        return pull(endpoint, season=season, item=item, reason="backfill", due_at=now)

    finished = wanted(seasons_between(rules.history_from, before(current)))
    pulls = [one(PLAYERS, current), one(DRAFT)]
    pulls += [one(TOTALS, season) for season in finished]
    pulls += [one(COMBINE, season) for season in wanted(seasons_between(rules.combine_from, current))]
    pulls += [one(ROSTER, season, team_id) for season in finished for team_id in TEAMS]
    return pulls
