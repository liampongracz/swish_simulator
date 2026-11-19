"""What the collector tests share: the saved responses, and a transport that answers with them."""

import gzip
import json
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from typing import Any

from swish.collectors.fetcher import Answer, NoAnswerError, Request
from swish.common import (
    EASTERN,
    CollectorsSettings,
    DailySettings,
    HostSettings,
    Settings,
    TimedSettings,
)
from tests.helpers import REPO_ROOT, FakeClock

RAW = REPO_ROOT / "tests" / "fixtures" / "raw"

# The game the saved stats.nba.com responses are for, and the game the saved live feed is for.
STATS_GAME = "0022500615"
LIVE_GAME = "0022500100"

# The saved schedule was fetched on this evening. It holds one day of preseason, the week of
# 9 to 15 November, two later days with games still to play, and the NBA Cup final.
SCHEDULE_FETCHED = datetime(2026, 11, 18, 23, 30, tzinfo=UTC)
WEEK_GAMES = 51

HOSTS = {
    "stats.nba.com": HostSettings(
        min_gap_seconds=1.0,
        max_gap_seconds=2.0,
        timeout_seconds=30,
        retry_after_seconds=[30, 120, 600],
        stop_after_failures=3,
        stop_for_seconds=3600,
    ),
    "cdn.nba.com": HostSettings(
        min_gap_seconds=1.0,
        max_gap_seconds=1.0,
        timeout_seconds=30,
        retry_after_seconds=[30, 120, 600],
        stop_after_failures=3,
        stop_for_seconds=3600,
    ),
    "ak-static.cms.nba.com": HostSettings(
        min_gap_seconds=1.0, max_gap_seconds=1.0, timeout_seconds=30, retry_after_seconds=[]
    ),
    "official.nba.com": HostSettings(
        min_gap_seconds=600, max_gap_seconds=600, timeout_seconds=30, retry_after_seconds=[]
    ),
}
DAILY = DailySettings(
    starts_at="06:00",
    repull_after_days=2,
    retry_turned_down_seconds=3600,
    give_up_after_seconds=86400,
    recheck_days=14,
)
TIMED = TimedSettings(
    injury_every_minutes=15,
    injury_try_after_seconds=[60, 120, 300, 600],
    lineups_from="09:00",
    lineups_every_minutes=5,
    lineups_every_minute_from=45,
    lineups_every_minute_to=15,
    referees_from="08:45",
    referees_every_minutes=60,
    referees_retry_seconds=600,
)
SETTINGS = Settings(collectors=CollectorsSettings(hosts=HOSTS, daily=DAILY, timed=TIMED))


def clock() -> FakeClock:
    return FakeClock(SCHEDULE_FETCHED)


@cache
def saved(name: str) -> bytes:
    """A saved response, such as nba_stats/boxscorehustlev2_0022500615."""
    return gzip.decompress((RAW / f"{name}.json.gz").read_bytes())


def schedule_file() -> bytes:
    return saved("nba_live/scheduleleaguev2_2026-27_ten_days")


def eastern(day: int, hour: int, minute: int = 0) -> datetime:
    """A time in November 2026 on the NBA's clock, as the UTC time a clock gives."""
    return datetime(2026, 11, day, hour, minute, tzinfo=EASTERN).astimezone(UTC)


def two_games_a_day() -> bytes:
    """The saved schedule with only the first two games of each date, to keep a day's plan small."""

    def cut(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            del day["games"][2:]

    return changed(schedule_file(), cut)


def changed(content: bytes, change: Callable[[Any], None]) -> bytes:
    """A saved response with something altered."""
    whole = json.loads(content)
    change(whole)
    return json.dumps(whole).encode()


def injury_report(words: str = "a report") -> bytes:
    """A stand-in for an injury report: a PDF of the size of a small real one."""
    return b"%PDF-1.7\n" + words.encode() + b"\n" + b"0" * 60_000


def lineups_file() -> bytes:
    return saved("nba_lineups/daily_lineups_20261117")


def referee_page(day: str = "November 13, 2026") -> bytes:
    """A stand-in for the referee assignments page. Nobody has saved a real one yet."""
    return f"<html><body><h1>Referee Assignments</h1><p>{day}</p><table></table></body></html>".encode()


def endpoint_of(request: Request) -> str:
    """The endpoint a request asks for, as the archive names it. The live feed's is ``playbyplay``."""
    last = request.url.rstrip("/").rsplit("/", 1)[-1]
    if last.startswith("playbyplay_"):
        return "playbyplay"
    if last.startswith("Injury-Report_"):
        return "injury_report"
    if last.startswith("00_daily_lineups_"):
        return "daily_lineups"
    if last == "referee-assignments":
        return "referee_assignments"
    return "scheduleleaguev2" if last == "scheduleLeagueV2.json" else last


def game_of(request: Request) -> str | None:
    if endpoint_of(request) == "playbyplay":
        return request.url.rsplit("_", 1)[-1].removesuffix(".json")
    return request.params.get("GameID")


class SavedResponses:
    """A transport that answers every request with the saved response for its endpoint.

    The saved game files are for one game, so the game ID asked for is written into the answer. Put an
    answer or an error in ``instead`` to have it given once, for the next request to that endpoint, put
    content in ``always`` to have an endpoint answer with it every time, and put content in ``for_game``
    to have one file of one game answer with it every time. ``pages`` holds what the injury report, the
    lineups file and the referee page answer with.
    """

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.instead: dict[str, list[Answer | NoAnswerError]] = {}
        self.always: dict[str, bytes] = {}
        self.for_game: dict[tuple[str, str], bytes] = {}
        self.schedule = schedule_file()
        # The pages and files the timed pulls ask for. A test changes these as its day goes on.
        self.pages: dict[str, bytes] = {
            "injury_report": injury_report(),
            "daily_lineups": lineups_file(),
            "referee_assignments": referee_page(),
        }

    def asked(self, host: str | None = None) -> list[str]:
        """The endpoints asked for, in order."""
        return [endpoint_of(request) for request in self.requests if host in (None, request.host)]

    def get(self, request: Request, timeout: float) -> Answer:
        self.requests.append(request)
        endpoint = endpoint_of(request)
        if self.instead.get(endpoint):
            scripted = self.instead[endpoint].pop(0)
            if isinstance(scripted, NoAnswerError):
                raise scripted
            return scripted
        if endpoint in self.always:
            return Answer(200, self.always[endpoint])
        if endpoint == "scheduleleaguev2":
            return Answer(200, self.schedule, {"Content-Type": "application/json", "Set-Cookie": "a=b"})
        if endpoint in self.pages:
            return Answer(200, self.pages[endpoint])
        game = game_of(request)
        assert game is not None
        if (endpoint, game) in self.for_game:
            return Answer(200, self.for_game[endpoint, game], {"Content-Type": "application/json"})
        if endpoint == "playbyplay":
            content = saved(f"nba_live/playbyplay_{LIVE_GAME}").replace(LIVE_GAME.encode(), game.encode())
        else:
            content = saved(f"nba_stats/{endpoint}_{STATS_GAME}").replace(STATS_GAME.encode(), game.encode())
        return Answer(200, content, {"Content-Type": "application/json"})
