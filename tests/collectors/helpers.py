"""What the collector tests share: the saved responses, and a transport that answers with them."""

import fcntl
import gzip
import hashlib
import json
import multiprocessing
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from swish.collectors import cli, long_runs, plans
from swish.collectors.fetcher import Answer, NoAnswerError, Request
from swish.collectors.gaps import Gap, Kind
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import odds
from swish.common import (
    EASTERN,
    BackfillStepSettings,
    CollectorsSettings,
    DailySettings,
    GapSettings,
    HostSettings,
    LocalSettings,
    OddsApiSettings,
    OddsBackfillSettings,
    OddsSettings,
    Paths,
    PropsSettings,
    ReferenceSettings,
    Settings,
    TimedSettings,
)
from tests.helpers import FAKE_KEY, REPO_ROOT, FakeClock, repo_paths

RAW = REPO_ROOT / "tests" / "fixtures" / "raw"

# The game the saved stats.nba.com responses are for, and the game the saved live feed is for.
STATS_GAME = "0022500615"
LIVE_GAME = "0022500100"

# The saved schedule was fetched on this evening. It holds one day of preseason, the week of
# 9 to 15 November, two later days with games still to play, and the NBA Cup final.
SCHEDULE_FETCHED = datetime(2026, 11, 18, 23, 30, tzinfo=UTC)
WEEK_GAMES = 51
# The files of that week: eight for each game, but for the one the list of known gaps says the NBA
# doesn't have, the matchup box score of OKC at POR on 10 November.
WEEK_FILES = WEEK_GAMES * 8 - 1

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
    "api.the-odds-api.com": HostSettings(
        min_gap_seconds=1.0, max_gap_seconds=1.0, timeout_seconds=20, retry_after_seconds=[5, 15, 30]
    ),
}
ODDS_HOST = "api.the-odds-api.com"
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
    # Around the clock, as the NBA issues them. The repository's own settings collect the daytime ones.
    injury_from="00:00",
    injury_to="23:59",
    injury_history_from="2026-27",
    lineups_from="09:00",
    lineups_every_minutes=5,
    lineups_every_minute_from=45,
    lineups_every_minute_to=10,
    referees_from="08:45",
    referees_every_minutes=60,
    referees_retry_seconds=600,
)
# A short history, so a test of the backfill fetches two seasons of rosters and not sixteen.
REFERENCE = ReferenceSettings(
    weekly_on="monday", history_from="2024-25", combine_from="2023-24", transactions_again_at="16:30"
)
GAPS = GapSettings(list_after_days=7, recheck_at_most=40, reask_after_days=90, reask_at_most=5)
ODDS = OddsSettings(
    grid_from="09:00",
    grid_every_minutes=15,
    pre_tip_minutes=15,
    also_before_start_minutes=[5],
    closing_minutes=1,
    morning_at="10:00",
    afternoon_at="17:00",
    afternoon_before_tip_minutes=60,
    priced_after_minutes=15,
    reserve_credits=2000,
    buy_back_days=1,
    props=PropsSettings(afternoon=["props_standard"], pre_tip=["props_standard"], closing=["props_standard"]),
    backfill=OddsBackfillSettings(
        seasons=["2026-27"],
        gap_seconds=0.2,
        keep_credits=1000,
        steps=[
            BackfillStepSettings(name="game lines", lines=True),
            BackfillStepSettings(name="standard props at closing", closing=["props_standard"]),
            BackfillStepSettings(
                name="standard props before the tip and in the afternoon",
                pre_tip=["props_standard"],
                afternoon=["props_standard"],
            ),
            BackfillStepSettings(name="alternate props at closing", closing=["props_alternate"]),
            BackfillStepSettings(
                name="standard props in the morning", morning=["props_standard"], needs_credits=15000
            ),
        ],
    ),
)
SETTINGS = Settings(
    local=LocalSettings(odds_api=OddsApiSettings(key=SecretStr(FAKE_KEY))),
    collectors=CollectorsSettings(
        hosts=HOSTS, daily=DAILY, timed=TIMED, reference=REFERENCE, gaps=GAPS, odds=ODDS
    ),
)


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
    return b"%PDF-1.7\n" + words.encode() + b"\n" + b"0" * 60_000 + b"\n%%EOF\n"


def lineups_file() -> bytes:
    return saved("nba_lineups/daily_lineups_20261117")


def transaction_log(rows: int = 5200, newest: str = "2026-11-12") -> bytes:
    """A stand-in for the NBA's transaction log, in the shape of the copy fetched on 30 November 2026:
    ``rows`` transactions, the newest on ``newest``. The real one is 4 MB, so none is saved here."""
    kinds = ("Signing", "Waive", "Trade")
    listed = [
        {
            "Transaction_Type": kinds[number % 3],
            "TRANSACTION_DATE": f"{newest}T00:00:00",
            "TRANSACTION_DESCRIPTION": f"Team {number % 30} moved player {number}.",
            "TEAM_ID": float(1610612737 + number % 30),
            "TEAM_SLUG": f"team-{number % 30}",
            "PLAYER_ID": float(1630000 + number),
            "PLAYER_SLUG": f"player-{number}",
            "Additional_Sort": 0.0,
            "GroupSort": f"{kinds[number % 3]} {number}",
        }
        for number in range(rows)
    ]
    columns = [{"Name": name, "DataType": "String"} for name in listed[0]] if listed else []
    return json.dumps({"NBA_Player_Movement": {"rows": listed, "columns": columns}}).encode()


def referee_page(day: str = "November 13, 2026", official: str = "Scott Foster (#48)") -> bytes:
    """A small stand-in for the referee assignments page, laid out as the real one is: the NBA's section
    and then the G League's. With no ``official`` its table is empty, as it is early in the morning."""
    row = f"<tr><td>Memphis @ Detroit</td><td>{official}</td></tr>" if official else ""
    other = "<tr><td>Maine @ Windy City</td><td>Jane Doe (#9)</td></tr>"
    return "".join(
        f'<h1 class="entry-title">{league} Referee Assignments</h1><div class="entry-meta">{day}</div>'
        f"<table><thead><tr><th>Game</th><th>Crew Chief</th></tr></thead><tbody>{rows}</tbody></table>"
        for league, rows in (("NBA", row), ("G League", other))
    ).encode()


def live_box_score(game_id: str) -> bytes:
    """A stand-in for a game's live box score, with the parts the NBA's file has and a player a side.

    Nobody has saved a real one yet. Its facts are those of Washington at Minnesota on 19 November
    2025, read from the NBA's file on 22 November 2026.
    """

    def team(team_id: int, city: str, name: str, tricode: str, periods: list[int]) -> dict[str, Any]:
        return {
            "teamId": team_id,
            "teamName": name,
            "teamCity": city,
            "teamTricode": tricode,
            "score": sum(periods),
            "inBonus": "1",
            "timeoutsRemaining": 1,
            "periods": [
                {"period": number, "periodType": "REGULAR", "score": score}
                for number, score in enumerate(periods, start=1)
            ],
            "players": [
                {"status": "ACTIVE", "personId": team_id + 1, "name": "A Starter", "played": "1"},
                {
                    "status": "INACTIVE",
                    "notPlayingReason": "INACTIVE_INJURY",
                    "personId": team_id + 2,
                    "name": "An Injured Player",
                    "played": "0",
                },
            ],
            "statistics": {"points": sum(periods)},
        }

    game = {
        "gameId": game_id,
        "gameTimeLocal": "2025-11-19T19:00:00-06:00",
        "gameTimeUTC": "2025-11-20T01:00:00Z",
        "gameTimeHome": "2025-11-19T19:00:00-06:00",
        "gameTimeAway": "2025-11-19T20:00:00-05:00",
        "gameEt": "2025-11-19T20:00:00-05:00",
        "duration": 140,
        "gameCode": "20251119/WASMIN",
        "gameStatusText": "Final",
        "gameStatus": 3,
        "regulationPeriods": 4,
        "period": 4,
        "gameClock": "PT00M00.00S",
        "attendance": 16578,
        "sellout": "0",
        "arena": {
            "arenaId": 61,
            "arenaName": "Target Center",
            "arenaCity": "Minneapolis",
            "arenaState": "MN",
            "arenaCountry": "US",
            "arenaTimezone": "America/Chicago",
        },
        "officials": [
            {"personId": 2004, "name": "Courtney Kirkland", "jerseyNum": "61", "assignment": "OFFICIAL1"},
            {"personId": 202026, "name": "Karl Lane", "jerseyNum": "77", "assignment": "OFFICIAL2"},
            {"personId": 1628954, "name": "Jenna Schroeder", "jerseyNum": "20", "assignment": "OFFICIAL3"},
        ],
        "homeTeam": team(1610612750, "Minnesota", "Timberwolves", "MIN", [34, 37, 23, 26]),
        "awayTeam": team(1610612764, "Washington", "Wizards", "WAS", [29, 17, 36, 27]),
    }
    meta = {"version": 1, "code": 200, "request": f"http://nba.cloud/games/{game_id}/boxscore?Format=json"}
    return json.dumps({"meta": meta, "game": game}).encode()


def blank_summary(game_id: str) -> bytes:
    """The blank form the NBA answers with for three summary box scores of 19 November 2025: every
    field empty, the game's own ID among them."""
    summary: dict[str, Any] = {
        "gameId": None,
        "gameCode": None,
        "gameStatus": 0,
        "gameStatusText": None,
        "period": 0,
        "gameClock": None,
        "gameTimeUTC": None,
        "gameEt": None,
        "awayTeamId": 0,
        "homeTeamId": 0,
        "duration": None,
        "attendance": 0,
        "sellout": 0,
        "arena": None,
        "officials": [],
        "broadcasters": None,
        "homeTeam": None,
        "awayTeam": None,
    }
    meta = {
        "version": 1,
        "request": f"http://nba.cloud/games/{game_id}/boxscoresummary?Format=json",
        "time": "2026-03-12T10:38:17.3817Z",
    }
    return json.dumps({"meta": meta, "boxScoreSummary": summary}).encode()


# The final score in the saved box scores, away team first.
SAVED_SCORE = (106, 111)


@cache
def _live_feed() -> bytes:
    """The saved live play-by-play, ending on the score the saved box scores have.

    The saved live feed is of another game than the saved box scores. Left as it is, every game a test
    collects would have a live play-by-play that disagrees with its box score, and the daily run would
    ask for each of them again.
    """

    def end_on_the_saved_score(whole: Any) -> None:
        actions = whole["game"]["actions"]
        for action in actions:
            for side, most in zip(("scoreAway", "scoreHome"), SAVED_SCORE, strict=True):
                if action.get(side) not in (None, ""):
                    action[side] = str(min(int(action[side]), most))
        actions[-1]["scoreAway"], actions[-1]["scoreHome"] = (str(points) for points in SAVED_SCORE)

    return changed(saved(f"nba_live/playbyplay_{LIVE_GAME}"), end_on_the_saved_score)


def short_live_feed(game_id: str, away: int, home: int) -> bytes:
    """A live play-by-play of three actions that ends on the score given: a basket, the end of the
    fourth period and the end of the game. The saved live feed is of another game than the saved box
    scores, so a test that holds one against the other needs this."""

    def action(number: int, kind: str, sub: str) -> dict[str, Any]:
        return {
            "actionNumber": number,
            "clock": "PT00M00.00S",
            "period": 4,
            "actionType": kind,
            "subType": sub,
            "scoreAway": str(away),
            "scoreHome": str(home),
        }

    actions = [action(1, "2pt", "Layup"), action(2, "period", "end"), action(3, "game", "end")]
    return json.dumps({"meta": {"version": 1}, "game": {"gameId": game_id, "actions": actions}}).encode()


def a_gap(game_id: str, endpoint: str, kind: str = "unavailable", source: str = "nba_stats") -> Gap:
    """A row of the list of known gaps for one file of one game."""
    return Gap(
        source=source,
        endpoint=endpoint,
        game_id=game_id,
        game_date=date(2026, 11, 9),
        game="AWY at HOM",
        kind=Kind(kind),
        reason="The NBA has nothing for it.",
        checked_on=date(2026, 11, 22),
    )


def endpoint_of(request: Request) -> str:
    """The endpoint a request asks for, as the archive names it. The live feed's is ``playbyplay``."""
    last = request.url.rstrip("/").rsplit("/", 1)[-1]
    if request.host == ODDS_HOST:
        if "/historical/" in request.url:
            return "historical_event_odds" if "/events/" in request.url else "historical_odds"
        return "event_odds" if "/events/" in request.url else "odds"
    if last.startswith("playbyplay_"):
        return "playbyplay"
    if last.startswith("boxscore_"):
        return "boxscore"
    if last.startswith("Injury-Report_"):
        return "injury_report"
    if last.startswith("00_daily_lineups_"):
        return "daily_lineups"
    if last == "referee-assignments":
        return "referee_assignments"
    if last == "NBA_Player_Movement.json":
        return "player_movement"
    return "scheduleleaguev2" if last == "scheduleLeagueV2.json" else last


def game_of(request: Request) -> str | None:
    if endpoint_of(request) in ("playbyplay", "boxscore"):
        return request.url.rsplit("_", 1)[-1].removesuffix(".json")
    return request.params.get("GameID")


def odds_event_id(game_id: str) -> str:
    """The ID the stand-in for The Odds API gives an NBA game."""
    return hashlib.md5(game_id.encode()).hexdigest()


class OddsApi:
    """A stand-in for The Odds API, which charges credits and says what is left in every answer.

    It lists the games of a schedule file that are on within a day of ``clock``, each starting ten
    minutes after the NBA's listed time, as the books have it. A game that is under way shows the time
    it really started, a little later still. Every game line and prop comes from one real game of the
    saved response, with the teams written over.
    """

    def __init__(self) -> None:
        self.clock: FakeClock | None = None
        self.remaining = 20_000
        self.used = 0
        # Prop markets that no book has posted, which come back with nothing and are not charged.
        self.not_posted: set[str] = set()
        # NBA game IDs the books don't list.
        self.unlisted: set[str] = set()
        # NBA game IDs the books list at another start until a time, and by how much it is off.
        self.listed_wrong: dict[str, tuple[datetime, timedelta]] = {}
        self.key = FAKE_KEY
        self.calls: list[tuple[str, int]] = []

    def _events(self, schedule: bytes, at: datetime | None) -> list[dict[str, Any]]:
        template = json.loads(saved("odds_api/odds_20261117"))[2]
        events = []
        for day in json.loads(schedule)["leagueSchedule"]["gameDates"]:
            for game in day["games"]:
                tip = datetime.fromisoformat(game["gameDateTimeUTC"].replace("Z", "+00:00"))
                if game["gameId"] in self.unlisted or not game["homeTeam"]["teamName"]:
                    continue
                if at is not None and not (at - timedelta(hours=3) <= tip <= at + timedelta(hours=30)):
                    continue
                start = tip + timedelta(minutes=10)
                wrong = self.listed_wrong.get(game["gameId"])
                if wrong is not None and (at is None or at < wrong[0]):
                    start += wrong[1]
                if at is not None and at >= start:
                    start += timedelta(minutes=2)
                names = [
                    f"{'Los Angeles' if team['teamCity'] == 'LA' else team['teamCity']} {team['teamName']}"
                    for team in (game["homeTeam"], game["awayTeam"])
                ]
                text = json.dumps(template)
                text = text.replace(template["home_team"], names[0]).replace(template["away_team"], names[1])
                event = json.loads(text)
                event["id"] = odds_event_id(game["gameId"])
                event["commence_time"] = f"{start:%Y-%m-%dT%H:%M:%SZ}"
                events.append(event)
        return sorted(events, key=lambda event: event["commence_time"])

    def _answer(self, endpoint: str, body: Any, cost: int) -> Answer:
        self.remaining -= cost
        self.used += cost
        self.calls.append((endpoint, cost))
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "X-Requests-Remaining": str(self.remaining),
            "X-Requests-Used": str(self.used),
            "X-Requests-Last": str(cost),
            "Set-Cookie": "a=b",
        }
        return Answer(200, json.dumps(body).encode(), headers)

    def get(self, request: Request, schedule: bytes) -> Answer:
        sent = request.secret_params.get("apiKey")
        if sent is None or sent.get_secret_value() != self.key or "apiKey" in request.params:
            body = {"message": "API key is not valid.", "error_code": "INVALID_KEY"}
            return Answer(401, json.dumps(body).encode())
        endpoint = endpoint_of(request)
        markets = request.params["markets"].split(",")
        regions = -(-len(request.params["bookmakers"].split(",")) // 10)
        if self.remaining <= 0:
            body = {"message": "Usage quota has been reached.", "error_code": "OUT_OF_USAGE_CREDITS"}
            return Answer(401, json.dumps(body).encode())
        now = self.clock.now() if self.clock is not None else None
        if endpoint == "odds":
            return self._answer(endpoint, self._events(schedule, now), len(markets) * regions)
        if endpoint == "historical_odds":
            at = datetime.fromisoformat(request.params["date"].replace("Z", "+00:00"))
            snapshot: dict[str, Any] = {
                "timestamp": f"{at - timedelta(minutes=at.minute % 5):%Y-%m-%dT%H:%M:%SZ}",
                "previous_timestamp": None,
                "next_timestamp": None,
                "data": self._events(schedule, at),
            }
            return self._answer(endpoint, snapshot, 10 * len(markets) * regions)
        event_id = request.url.rsplit("/", 2)[-2]
        past = endpoint == "historical_event_odds"
        listed = {event["id"]: event for event in self._events(schedule, None)}
        if event_id not in listed:
            body = {"message": "Event not found.", "error_code": "EVENT_NOT_FOUND"}
            return Answer(404, json.dumps(body).encode())
        posted = [market for market in markets if market not in self.not_posted]
        event = listed[event_id] | {
            "bookmakers": [
                {
                    "key": "draftkings",
                    "title": "DraftKings",
                    "markets": [
                        {
                            "key": market,
                            "last_update": "2026-11-13T23:00:00Z",
                            "outcomes": [
                                {"name": "Over", "description": "A Player", "price": -112, "point": 20.5},
                                {"name": "Under", "description": "A Player", "price": -108, "point": 20.5},
                            ],
                        }
                        for market in posted
                    ],
                }
            ]
        }
        if past:
            at = datetime.fromisoformat(request.params["date"].replace("Z", "+00:00"))
            taken = f"{at - timedelta(minutes=at.minute % 5):%Y-%m-%dT%H:%M:%SZ}"
            wrapped = {"timestamp": taken, "previous_timestamp": None, "next_timestamp": None, "data": event}
            return self._answer(endpoint, wrapped, 10 * len(posted) * regions)
        return self._answer(endpoint, event, len(posted) * regions)


# The Lakers, whose 2024-25 roster is the saved one, and the player whose details are saved.
SAVED_TEAM = "1610612747"
SAVED_PLAYER = "1629029"
REFERENCE_ENDPOINTS = (
    "commonteamroster",
    "leaguedashplayerstats",
    "draftcombinestats",
    "drafthistory",
    "playerindex",
    "commonplayerinfo",
)


def a_deploy_holds(monkeypatch: pytest.MonkeyPatch, begun: Callable[[], bool]) -> None:
    """Have the long commands run as they do in the live copy, which a deploy holds once ``begun``."""
    monkeypatch.setattr(cli, "ends_for_a_deploy", long_runs.DeployClock)
    monkeypatch.setattr(long_runs, "held", lambda paths: begun())


class Awake:
    """A stand-in for the program that keeps the Mac awake."""

    ended = False

    def terminate(self) -> None:
        self.ended = True


def stats_answer(
    name: str, headers: list[str], rows: list[list[Any]], parameters: dict[str, Any] | None = None
) -> bytes:
    """An answer in the shape stats.nba.com gives: what it was asked with, and one table of rows under
    its column names."""
    table = {"name": name, "headers": headers, "rowSet": rows}
    return json.dumps({"parameters": parameters or {}, "resultSets": [table]}).encode()


class ReferenceData:
    """A stand-in for the stats.nba.com endpoints the reference collector asks.

    Every team's roster is the Lakers' saved one of 2024-25 with the team and the season asked for
    written in, and its players given IDs of the team's own, so no player is on two teams. The Lakers
    keep their real players. The combine and a player's details are the saved answers with the season
    or the player written in. The season totals, the draft history and the player index are too big
    to save, so they are built here: the totals list every player on a roster and those in
    ``waived``, who played and are on none.
    """

    def __init__(self) -> None:
        # Players who played in every season and are on no roster.
        self.waived: list[int] = [9001, 9002, 9003]
        # Seasons whose totals come back with no players, as before a season's first game.
        self.not_begun: set[str] = set()

    def _players(self, team_id: str) -> list[int]:
        real = [
            row[14]
            for row in json.loads(saved(f"nba_stats/commonteamroster_{SAVED_TEAM}_2024-25"))["resultSets"][0][
                "rowSet"
            ]
        ]
        if team_id == SAVED_TEAM:
            return real
        base = (int(team_id) - 1610612700) * 100
        return [base + number for number in range(len(real))]

    def everyone(self) -> list[int]:
        """Every player on one of the 30 rosters."""
        from swish.collectors.sources import reference

        return [player for team_id in reference.TEAMS for player in self._players(team_id)]

    def roster(self, team_id: str, season: str) -> bytes:
        def write(whole: Any) -> None:
            players, coaches = whole["resultSets"]
            for row, player in zip(players["rowSet"], self._players(team_id), strict=True):
                row[0], row[1], row[14] = int(team_id), season[:4], player
            for row in coaches["rowSet"]:
                row[0], row[1] = int(team_id), season[:4]

        return changed(saved(f"nba_stats/commonteamroster_{SAVED_TEAM}_2024-25"), write)

    def get(self, request: Request) -> Answer:
        endpoint, asked = endpoint_of(request), request.params
        if endpoint == "commonteamroster":
            content = self.roster(asked["TeamID"], asked["Season"])
        elif endpoint == "leaguedashplayerstats":
            played = [] if asked["Season"] in self.not_begun else [*self.everyone(), *self.waived]
            content = stats_answer(
                "LeagueDashPlayerStats",
                ["PLAYER_ID", "PLAYER_NAME", "AGE", "GP", "MIN"],
                [[player, f"Player {player}", 25.0, 60, 1500.0] for player in played],
                {"Season": asked["Season"]},
            )
        elif endpoint == "draftcombinestats":

            def season(whole: Any) -> None:
                for row in whole["resultSets"][0]["rowSet"]:
                    row[0] = asked["SeasonYear"][:4]

            content = changed(saved("nba_stats/draftcombinestats_2024-25"), season)
        elif endpoint == "drafthistory":
            rows = [[number, f"Pick {number}", str(1947 + number // 70)] for number in range(1, 5601)]
            content = stats_answer("DraftHistory", ["PERSON_ID", "PLAYER_NAME", "SEASON"], rows)
        elif endpoint == "playerindex":
            count = 5201 if asked.get("Historical") == "1" else 130
            rows = [[number, f"Player {number}", "G"] for number in range(1, count + 1)]
            content = stats_answer("PlayerIndex", ["PERSON_ID", "PLAYER_LAST_NAME", "POSITION"], rows)
        else:

            def player(whole: Any) -> None:
                whole["resultSets"][0]["rowSet"][0][0] = int(asked["PlayerID"])

            content = changed(saved(f"nba_stats/commonplayerinfo_{SAVED_PLAYER}"), player)
        return Answer(200, content, {"Content-Type": "application/json"})


class SavedResponses:
    """A transport that answers every request with the saved response for its endpoint.

    The saved game files are for one game, so the game ID asked for is written into the answer. The
    live box score is a stand-in built for the game asked for, and ``reference`` answers for the
    reference collector's endpoints. Put an
    answer or an error in ``instead`` to have it given once, for the next request to that endpoint, put
    content in ``always`` to have an endpoint answer with it every time, and put content in ``for_game``
    to have one file of one game answer with it every time. ``pages`` holds what the injury report, the
    lineups file, the referee page and the transaction log answer with.
    """

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.instead: dict[str, list[Answer | NoAnswerError]] = {}
        self.always: dict[str, bytes] = {}
        self.for_game: dict[tuple[str, str], bytes] = {}
        # The files of a game the NBA says it doesn't have: each is answered with 404.
        self.gone: set[tuple[str, str]] = set()
        self.schedule = schedule_file()
        # The pages and files the timed pulls ask for. A test changes these as its day goes on.
        self.pages: dict[str, bytes] = {
            "injury_report": injury_report(),
            "daily_lineups": lineups_file(),
            "referee_assignments": referee_page(),
            "player_movement": transaction_log(),
        }
        # Injury reports the NBA doesn't have: a request whose address holds one of these is answered
        # with 403. With ``reports_refused`` every report is, as when the host turns a computer away.
        self.no_report: set[str] = set()
        self.reports_refused = False
        # The stand-in for The Odds API. Give it a clock to have it list only the games that are near.
        self.odds = OddsApi()
        # The stand-in for the reference collector's endpoints.
        self.reference = ReferenceData()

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
        if request.host == ODDS_HOST:
            return self.odds.get(request, self.schedule)
        if endpoint == "scheduleleaguev2":
            return Answer(200, self.schedule, {"Content-Type": "application/json", "Set-Cookie": "a=b"})
        if endpoint == "injury_report" and (
            self.reports_refused or any(part in request.url for part in self.no_report)
        ):
            return Answer(403, b"<html>Access Denied</html>")
        if endpoint in self.pages:
            return Answer(200, self.pages[endpoint])
        if endpoint in REFERENCE_ENDPOINTS:
            return self.reference.get(request)
        game = game_of(request)
        assert game is not None
        if (endpoint, game) in self.gone:
            return Answer(404, b"Not Found")
        if (endpoint, game) in self.for_game:
            return Answer(200, self.for_game[endpoint, game], {"Content-Type": "application/json"})
        if endpoint == "boxscore":
            content = live_box_score(game)
        elif endpoint == "playbyplay":
            content = _live_feed().replace(LIVE_GAME.encode(), game.encode())
        else:
            content = saved(f"nba_stats/{endpoint}_{STATS_GAME}").replace(STATS_GAME.encode(), game.encode())
        return Answer(200, content, {"Content-Type": "application/json"})


# Two programs at once. What each does is here and not in a test module, so that a program started afresh
# can import it.


def at_once(work: Callable[[Path, int, int], None], home: Path, programs: int) -> None:
    """Run ``work`` in several programs at the same time. Each hears its number and how many there are."""
    start = multiprocessing.get_context("spawn").Process
    started = [start(target=work, args=(home, number, programs)) for number in range(programs)]
    for program in started:
        program.start()
    for program in started:
        program.join(60)
    assert [program.exitcode for program in started] == [0] * programs


def plan_some_days(home: Path, number: int, programs: int) -> None:
    """Write five days' plans of two pulls each. No two programs plan the same day."""
    paths = repo_paths(home)
    now = eastern(13, 6)
    for turn in range(5):
        day = date(2026, 11, 13) + timedelta(days=number + programs * turn)
        pulls = [
            PlannedPull(collector="games", source="nba_stats", endpoint=name, reason="scheduled", due_at=now)
            for name in ("boxscoretraditionalv3", "gamerotation")
        ]
        plans.write_plan(paths, day, pulls, settled=True, now=now)


def note_many_credits(home: Path, number: int, programs: int) -> None:
    """Record 20 counts of the credits, each a little newer and lower than the last."""
    paths = repo_paths(home)
    for turn in range(20):
        used = number + programs * turn
        counts = {odds.REMAINING: str(20_000 - used), odds.USED: str(used)}
        odds.note_credits(paths, counts, eastern(13, 9) + timedelta(seconds=used))


@contextmanager
def another_backfill(paths: Paths, name: str) -> Iterator[None]:
    """Have another program run a backfill meanwhile."""
    file = paths.backfill_lock_file(name)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
