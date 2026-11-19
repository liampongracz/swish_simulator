"""Requests to the NBA's own hosts, built from nba_api's definitions.

nba_api knows each endpoint's address, its parameters and the headers the NBA expects, and it is kept
up to date when the NBA changes them. swish takes those from nba_api and sends the request itself,
through the fetcher, for two reasons: every request then waits for its turn at the host, and the bytes
saved are the ones that arrived, not a copy nba_api has already read and rearranged.
"""

from typing import Any

from nba_api.live.nba.endpoints.playbyplay import PlayByPlay as LivePlayByPlay
from nba_api.live.nba.library.http import STATS_HEADERS as LIVE_HEADERS
from nba_api.live.nba.library.http import NBALiveHTTP
from nba_api.stats.library.http import STATS_HEADERS, NBAStatsHTTP

from swish.collectors.fetcher import Request

# The hosts, as config/collectors.toml names them.
STATS_HOST = "stats.nba.com"
LIVE_HOST = "cdn.nba.com"

# The sources, as the archive names them.
STATS_SOURCE = "nba_stats"
LIVE_SOURCE = "nba_live"

# The current season's schedule, a plain file beside the live feed. nba_api has no entry for it.
SCHEDULE_FILE_URL = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"

# nba_api also offers brotli, which the requests library can't unpack without an extra package.
_ENCODINGS = "gzip, deflate"


def stats_request(endpoint: Any, **arguments: str) -> Request:
    """A request to a stats.nba.com endpoint, given its nba_api class and that class's arguments."""
    # nba_api fills in the endpoint's parameters and their defaults. Nothing is sent here.
    built = endpoint(**arguments, get_request=False)
    params = {name: str(value) for name, value in sorted(built.parameters.items()) if value is not None}
    return Request(
        host=STATS_HOST,
        url=NBAStatsHTTP.base_url.format(endpoint=endpoint.endpoint),
        params=params,
        headers=STATS_HEADERS | {"Accept-Encoding": _ENCODINGS},
    )


def live_play_by_play_request(game_id: str) -> Request:
    """A request for one game's file in the live play-by-play feed."""
    return Request(
        host=LIVE_HOST,
        url=NBALiveHTTP.base_url.format(endpoint=LivePlayByPlay.endpoint_url.format(game_id=game_id)),
        headers=LIVE_HEADERS | {"Accept-Encoding": _ENCODINGS},
    )


def schedule_file_request() -> Request:
    """A request for the current season's schedule file."""
    return Request(
        host=LIVE_HOST, url=SCHEDULE_FILE_URL, headers=LIVE_HEADERS | {"Accept-Encoding": _ENCODINGS}
    )
