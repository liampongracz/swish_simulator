"""What the collector tests share: the saved responses, and a transport that answers with them."""

import gzip
import json
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from typing import Any

from swish.collectors.fetcher import Answer, NoAnswerError, Request
from swish.common import CollectorsSettings, HostSettings, Settings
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
}
SETTINGS = Settings(collectors=CollectorsSettings(hosts=HOSTS))


def clock() -> FakeClock:
    return FakeClock(SCHEDULE_FETCHED)


@cache
def saved(name: str) -> bytes:
    """A saved response, such as nba_stats/boxscorehustlev2_0022500615."""
    return gzip.decompress((RAW / f"{name}.json.gz").read_bytes())


def schedule_file() -> bytes:
    return saved("nba_live/scheduleleaguev2_2026-27_ten_days")


def changed(content: bytes, change: Callable[[Any], None]) -> bytes:
    """A saved response with something altered."""
    whole = json.loads(content)
    change(whole)
    return json.dumps(whole).encode()


def endpoint_of(request: Request) -> str:
    """The endpoint a request asks for, as the archive names it. The live feed's is ``playbyplay``."""
    last = request.url.rsplit("/", 1)[-1]
    if last.startswith("playbyplay_"):
        return "playbyplay"
    return "scheduleleaguev2" if last == "scheduleLeagueV2.json" else last


def game_of(request: Request) -> str | None:
    if endpoint_of(request) == "playbyplay":
        return request.url.rsplit("_", 1)[-1].removesuffix(".json")
    return request.params.get("GameID")


class SavedResponses:
    """A transport that answers every request with the saved response for its endpoint.

    The saved game files are for one game, so the game ID asked for is written into the answer. Put an
    answer or an error in ``instead`` to have it given once, for the next request to that endpoint, and
    put content in ``always`` to have an endpoint answer with it every time.
    """

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.instead: dict[str, list[Answer | NoAnswerError]] = {}
        self.always: dict[str, bytes] = {}
        self.schedule = schedule_file()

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
        game = game_of(request)
        assert game is not None
        if endpoint == "playbyplay":
            content = saved(f"nba_live/playbyplay_{LIVE_GAME}").replace(LIVE_GAME.encode(), game.encode())
        else:
            content = saved(f"nba_stats/{endpoint}_{STATS_GAME}").replace(STATS_GAME.encode(), game.encode())
        return Answer(200, content, {"Content-Type": "application/json"})
