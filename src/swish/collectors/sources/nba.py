"""Requests to the NBA's own hosts, built from nba_api's definitions.

nba_api knows each endpoint's address, its parameters and the headers the NBA expects, and it is kept
up to date when the NBA changes them. swish takes those from nba_api and sends the request itself,
through the fetcher, for two reasons: every request then waits for its turn at the host, and the bytes
saved are the ones that arrived, not a copy nba_api has already read and rearranged.
"""

from datetime import date
from typing import Any

from nba_api.live.nba.endpoints.boxscore import BoxScore as LiveBoxScore
from nba_api.live.nba.endpoints.playbyplay import PlayByPlay as LivePlayByPlay
from nba_api.live.nba.library.http import STATS_HEADERS as LIVE_HEADERS
from nba_api.live.nba.library.http import NBALiveHTTP
from nba_api.stats.library.http import STATS_HEADERS, NBAStatsHTTP

from swish.collectors.fetcher import Request

# The hosts, as config/collectors.toml names them.
STATS_HOST = "stats.nba.com"
LIVE_HOST = "cdn.nba.com"
INJURY_HOST = "ak-static.cms.nba.com"
OFFICIALS_HOST = "official.nba.com"

# The sources, as the archive names them.
STATS_SOURCE = "nba_stats"
LIVE_SOURCE = "nba_live"
INJURY_SOURCE = "nba_injury"
LINEUPS_SOURCE = "nba_lineups"
TRANSACTIONS_SOURCE = "nba_transactions"
OFFICIALS_SOURCE = "nba_officials"

# The current season's schedule, a plain file beside the live feed. nba_api has no entry for it.
SCHEDULE_FILE_URL = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"

# Four plain files and pages that nba_api has no entry for. The injury report's name carries its date
# and its time, such as 2026-11-18 and 05_15PM. The lineups file's carries its date, as 20261118.
INJURY_REPORT_URL = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{day}_{stamp}.pdf"
LINEUPS_FILE_URL = "https://stats.nba.com/js/data/leaders/00_daily_lineups_{day:%Y%m%d}.json"
REFEREE_PAGE_URL = "https://official.nba.com/referee-assignments/"
# The NBA's transaction log, the file nba.com's transactions page reads. One file for every move since
# July 2015.
TRANSACTION_LOG_URL = "https://stats.nba.com/js/data/playermovement/NBA_Player_Movement.json"

# nba_api also offers brotli, which the requests library can't unpack without an extra package.
_ENCODINGS = "gzip, deflate"

# What a browser sends for a page or a file on the NBA's sites.
_BROWSER_HEADERS = {
    "User-Agent": LIVE_HEADERS["User-Agent"],
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
    "Accept-Encoding": _ENCODINGS,
}


def stats_request(endpoint: Any, *, blanks: bool = False, **arguments: str) -> Request:
    """A request to a stats.nba.com endpoint, given its nba_api class and that class's arguments.

    A parameter nba_api leaves without a value is left out. With ``blanks`` it is sent empty, which is
    what nba_api itself sends.
    """
    # nba_api fills in the endpoint's parameters and their defaults. Nothing is sent here.
    built = endpoint(**arguments, get_request=False)
    params = {
        name: "" if value is None else str(value)
        for name, value in sorted(built.parameters.items())
        if blanks or value is not None
    }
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


def live_box_score_request(game_id: str) -> Request:
    """A request for one game's file in the live box score feed."""
    return Request(
        host=LIVE_HOST,
        url=NBALiveHTTP.base_url.format(endpoint=LiveBoxScore.endpoint_url.format(game_id=game_id)),
        headers=LIVE_HEADERS | {"Accept-Encoding": _ENCODINGS},
    )


def schedule_file_request() -> Request:
    """A request for the current season's schedule file."""
    return Request(
        host=LIVE_HOST, url=SCHEDULE_FILE_URL, headers=LIVE_HEADERS | {"Accept-Encoding": _ENCODINGS}
    )


def injury_report_request(day: date, stamp: str) -> Request:
    """A request for one injury report file. ``stamp`` is its Eastern time as the name has it: 05_15PM."""
    return Request(
        host=INJURY_HOST,
        url=INJURY_REPORT_URL.format(day=day.isoformat(), stamp=stamp),
        headers=_BROWSER_HEADERS,
    )


def lineups_file_request(day: date) -> Request:
    """A request for one day's lineups file.

    stats.nba.com answers for a file it doesn't have by redirecting in a circle, so redirects are not
    followed and the redirect is the answer.
    """
    return Request(
        host=STATS_HOST,
        url=LINEUPS_FILE_URL.format(day=day),
        headers=STATS_HEADERS | {"Accept-Encoding": _ENCODINGS},
        follow_redirects=False,
    )


def transaction_log_request() -> Request:
    """A request for the transaction log, asked for as the lineups file is, from the same host."""
    return Request(
        host=STATS_HOST,
        url=TRANSACTION_LOG_URL,
        headers=STATS_HEADERS | {"Accept-Encoding": _ENCODINGS},
        follow_redirects=False,
    )


def referee_page_request() -> Request:
    """A request for the referee assignments page, which shows the current day only."""
    return Request(host=OFFICIALS_HOST, url=REFEREE_PAGE_URL, headers=_BROWSER_HEADERS)
