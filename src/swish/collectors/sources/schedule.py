"""The schedule collector: the season's games, their tip times and which are finished.

Every other collector asks the schedule which games exist. The current season comes from the NBA's
schedule file, which sits beside the live feed. A past season comes from stats.nba.com, which takes the
season as a parameter. Both answer in the same shape and are filed under the same endpoint name.

A schedule is saved only when it has changed since the last pull that day, and only if it still lists
every game the last saved copy has as finished, and nearly as many games in all. A few fewer is normal: a
playoff series that ends early drops the games it no longer needs, and a cancelled game goes.

This module also reads a saved schedule, as far as the collectors need: which games to pull. The full
parse into tables belongs to the parsers. Both read a tip time and a postponed game the same way: a game
whose time isn't set is listed at midnight Eastern or as TBD, and has no tip time here. A postponed game
has none either, whatever time it is still listed at, so nothing is planned for it until it has a new one.
"""

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any

from nba_api.stats.endpoints.scheduleleaguev2 import ScheduleLeagueV2

from swish.archive import Companion, Pull, newest, read_content, seasons
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Check, Job
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba
from swish.common import EASTERN, Paths

ENDPOINT = "scheduleleaguev2"
# The name a plan file gives this collector.
COLLECTOR = "schedule"

# The third digit of a game ID says what kind of game it is. Preseason (1) and All-Star (3) games are
# left out: no feature uses them.
KINDS = {"2": "regular season", "4": "playoffs", "5": "play-in", "6": "NBA Cup final"}
IN_PROGRESS = 2
FINISHED = 3

# A new copy that lists under this share of the games the last one does was cut short. A whole playoffs
# of series that end early drops 45 of the 1,300 games a season lists, under 4% of them.
_LEAST_LISTED = 0.9

# What the schedule writes in place of a tip time: for a game whose time isn't set, and for one that is off.
_TIME_NOT_SET = "TBD"
_OFF = frozenset({"PPD", "POSTPONED"})

_SEASON = re.compile(r"\d{4}-\d{2}")
_GAME_ID = re.compile(r"00\d{8}")


@dataclass(frozen=True)
class Game:
    """One game on the schedule, as far as a collector needs to know it."""

    game_id: str
    season: str
    # The date the game is played on, in Eastern time. This is the date the NBA files it under.
    day: date
    away: str
    home: str
    status: int
    # None for a game whose time isn't set, and for one that is postponed.
    tip_at: datetime | None = None
    # The teams' names without their cities, such as Knicks and 76ers. Other sources name a team in
    # full, and its name ends with this.
    away_name: str = ""
    home_name: str = ""
    # The game is off, and has no new date yet.
    postponed: bool = False

    @property
    def finished(self) -> bool:
        return self.status == FINISHED and not self.postponed

    @property
    def in_progress(self) -> bool:
        return self.status == IN_PROGRESS and not self.postponed

    @property
    def kind(self) -> str:
        return KINDS[self.game_id[2]]


@dataclass(frozen=True)
class Schedule:
    """A schedule file, read. ``games`` holds the kinds of game swish collects, in date order."""

    season: str
    games: tuple[Game, ...]
    # Every game the file lists, with the preseason and All-Star games.
    listed: int
    fetched_at: datetime | None = None


def _games(raw: Any) -> Iterator[Any]:
    for day in raw["gameDates"]:
        yield from day["games"]


def _time(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _words(entry: Any) -> str:
    return str(entry.get("gameStatusText") or "").strip().upper()


def _postponed(entry: Any) -> bool:
    return entry.get("postponedStatus") == "Y" or _words(entry) in _OFF


def _tip(entry: Any) -> datetime | None:
    """When a listed game tips off, or None when it has no time: not set yet, or postponed."""
    if _postponed(entry) or _words(entry) == _TIME_NOT_SET:
        return None
    # The Eastern time is written with a Z too, so it is only good for the hour and minute it shows.
    shown, tip_at = _time(entry.get("gameDateTimeEst")), _time(entry.get("gameDateTimeUTC"))
    if tip_at is None:
        return None
    for each in (shown, tip_at.astimezone(EASTERN)):
        if each is not None and (each.hour, each.minute) == (0, 0):
            return None
    return tip_at


def read(content: bytes) -> Schedule:
    """Read a schedule file. Raises ValueError, with the reason, when it isn't one."""
    try:
        league = json.loads(content)["leagueSchedule"]
        season = str(league["seasonYear"])
        entries = list(_games(league))
        games = [
            Game(
                game_id=str(entry["gameId"]),
                season=season,
                day=date.fromisoformat(str(entry["gameDateEst"])[:10]),
                away=str(entry["awayTeam"]["teamTricode"] or ""),
                home=str(entry["homeTeam"]["teamTricode"] or ""),
                status=int(entry["gameStatus"]),
                tip_at=_tip(entry),
                away_name=str(entry["awayTeam"].get("teamName") or ""),
                home_name=str(entry["homeTeam"].get("teamName") or ""),
                postponed=_postponed(entry),
            )
            for entry in entries
            if _GAME_ID.fullmatch(str(entry["gameId"])) and str(entry["gameId"])[2] in KINDS
        ]
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("it is not valid JSON") from None
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError(
            f"it doesn't have the shape of a schedule ({type(error).__name__}: {error})"
        ) from None
    if not _SEASON.fullmatch(season):
        raise ValueError(f'its season is "{season}", which is not a season')
    games.sort(key=lambda game: (game.day, game.game_id))
    return Schedule(season=season, games=tuple(games), listed=len(entries))


def newest_saved(paths: Paths, season: str) -> Companion | None:
    """The newest saved schedule for a season, from either host, or None."""
    found = [
        companion
        for source in (nba.LIVE_SOURCE, nba.STATS_SOURCE)
        if (companion := newest(paths, source, ENDPOINT, season)) is not None
    ]
    return max(found, key=lambda companion: companion.fetched_at, default=None)


def saved_seasons(paths: Paths) -> list[str]:
    """The seasons a schedule has been saved for, oldest first."""
    return sorted({*seasons(paths, nba.LIVE_SOURCE, ENDPOINT), *seasons(paths, nba.STATS_SOURCE, ENDPOINT)})


def load(paths: Paths, season: str) -> Schedule | None:
    """The newest saved schedule for a season, read, or None if none is saved."""
    companion = newest_saved(paths, season)
    if companion is None:
        return None
    return replace(read(read_content(paths, companion)), fetched_at=companion.fetched_at)


def load_all(paths: Paths) -> list[Schedule]:
    """The newest saved schedule of each season, oldest season first."""
    return [loaded for season in saved_seasons(paths) if (loaded := load(paths, season)) is not None]


def season_of(day: date, schedules: Iterable[Schedule]) -> str:
    """The season a date belongs to, for a file that is about a date and not a game.

    The saved schedules say, when one covers the date. Otherwise the calendar does: a season starts in
    the autumn and is over by July.
    """
    for each in schedules:
        if each.games and each.games[0].day <= day <= each.games[-1].day:
            return each.season
    first_year = day.year if day.month >= 7 else day.year - 1
    return f"{first_year}-{(first_year + 1) % 100:02d}"


def _check(paths: Paths, wanted: str | None) -> Check:
    def check(content: bytes) -> str | None:
        try:
            schedule = read(content)
        except ValueError as error:
            return str(error)
        if wanted is not None and schedule.season != wanted:
            return f"it is the {schedule.season} schedule, and {wanted} was asked for"
        if not schedule.games:
            return "it lists no games"
        last = load(paths, schedule.season)
        if last is None:
            return None
        if schedule.listed < _LEAST_LISTED * last.listed:
            return (
                f"it lists {schedule.listed:,} games, far fewer than the {last.listed:,} in the last saved "
                "copy"
            )
        listed = {game.game_id for game in schedule.games}
        gone = [game.game_id for game in last.games if game.finished and game.game_id not in listed]
        if gone:
            return (
                f"it no longer lists {len(gone):,} of the finished games in the last saved copy, such as "
                f"{gone[0]}"
            )
        return None

    return check


def _fill_season(pull: Pull, content: bytes) -> Pull:
    """File the current schedule under the season it says it is for."""
    try:
        return replace(pull, season=read(content).season)
    except ValueError:
        return pull


def job(paths: Paths, season: str | None = None, reason: str = "manual") -> Job:
    """The job that pulls a schedule: the current season's, or the season named."""
    if season is None:
        request = nba.schedule_file_request()
        pull = Pull(source=nba.LIVE_SOURCE, endpoint=ENDPOINT, url=request.url, reason=reason)
        return Job(pull, request, _check(paths, None), only_if_changed=True, fill=_fill_season)
    if not _SEASON.fullmatch(season) or (int(season[:4]) + 1) % 100 != int(season[5:]):
        raise CollectorError(f'"{season}" is not a season. Write it like 2025-26.')
    request = nba.stats_request(ScheduleLeagueV2, season=season)
    pull = Pull(
        source=nba.STATS_SOURCE,
        endpoint=ENDPOINT,
        params=dict(request.params),
        season=season,
        url=request.url,
        reason=reason,
    )
    return Job(pull, request, _check(paths, season), only_if_changed=True)


def planned(start: datetime, end: datetime) -> PlannedPull:
    """The schedule pull in the plan of the collecting day that runs from ``start`` to ``end``.

    A schedule can't be fetched as it stood on a past day, so the pull expires when its day ends.
    """
    return PlannedPull(
        collector=COLLECTOR,
        source=nba.LIVE_SOURCE,
        endpoint=ENDPOINT,
        slot_at=start,
        reason="scheduled",
        due_at=start,
        expires_at=end,
        not_before=start,
    )
