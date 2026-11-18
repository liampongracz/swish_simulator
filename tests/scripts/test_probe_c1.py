"""The C1 probe, run against a stand-in for every host. No test here calls a real source."""

import gzip
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests

from scripts.probe_c1 import analysis, fetch, report, sections, watch
from tests.helpers import FAKE_KEY

TODAY = date(2026, 11, 18)
YESTERDAY = TODAY - timedelta(days=1)
TIP = datetime(2026, 11, 18, 0, 30, tzinfo=UTC)  # 7:30 PM Eastern on November 17, in standard time
DAYLIGHT_TIP = datetime(2026, 10, 28, 23, 30, tzinfo=UTC)  # 7:30 PM Eastern on October 28, in daylight time
QUARTER_HOURS_FROM = date(2025, 12, 22)
ALL_STAR_BREAK = (date(2022, 2, 17), date(2022, 2, 21))
ZONES_FROM = (2023, 700)
REPORT_NAME = re.compile(r"Injury-Report_(\d{4}-\d{2}-\d{2})_(\d{2})(?:_(\d{2}))?[AP]M\.pdf$")


class Response:
    def __init__(self, status: int = 200, payload: Any = None, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = b"" if payload is None else json.dumps(payload).encode()
        self.headers = headers or {}


def game_file(season: int, number: int) -> dict[str, Any]:
    foul: dict[str, Any] = {
        "actionType": "foul",
        "x": None,
        "y": None,
        "foulDrawnPersonId": 7,
        "officialId": 3,
    }
    if (season, number) >= ZONES_FROM:
        foul["area"] = "Restricted Area"
    start = {"actionType": "period", "subType": "start", "timeActual": f"{season}-11-01T00:10:00Z"}
    return {"game": {"actions": [start, *([foul] * 40), {"actionType": "game", "subType": "end"}]}}


def lineups_file(day: date) -> dict[str, Any]:
    status = "Expected" if day == TODAY else "Confirmed"
    game, tip = ("0022600050", DAYLIGHT_TIP) if day == sections.DAYLIGHT_DAY else ("0022600200", TIP)
    stamp = (tip - timedelta(minutes=35)).astimezone(analysis.EASTERN).replace(tzinfo=None).isoformat()
    players = [
        {"playerName": f"Player {index}", "lineupStatus": status, "position": "G", "timestamp": stamp}
        for index in range(5)
    ]
    bench = {"playerName": "Bench", "lineupStatus": status, "position": "", "rosterStatus": "Inactive"}
    teams = {
        side: {"teamAbbreviation": name, "players": [*players, bench]}
        for side, name in (("homeTeam", "BOS"), ("awayTeam", "PHI"))
    }
    return {"games": [{"gameId": game, **teams}]}


def box_score(*, numbers: bool, broadcasters: bool = True) -> dict[str, Any]:
    players = [
        {"personId": index, "statistics": {"points": int(numbers), "minutes": "12:00"}} for index in range(9)
    ]
    teams = {"homeTeam": {"players": players}, "awayTeam": {"players": players}}
    shown_on = {"nationalBroadcasters": ["a network"] if broadcasters else []}
    return {"boxScore": {**teams, "officials": [1, 2], "broadcasters": shown_on}}


class Hosts:
    """Stands in for requests.Session, and answers as each host is assumed to."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, url: str, **options: Any) -> Response:
        parameters = dict(options["params"])
        self.calls.append((method, url))
        host, path = urlsplit(url).netloc, urlsplit(url).path
        if host == "cdn.nba.com" and "playbyplay_" in path:
            game = path.rsplit("_", 1)[-1].removesuffix(".json")
            season, number = 2000 + int(game[3:5]), int(game[5:])
            return Response(payload=game_file(season, number)) if season >= 2017 else Response(403)
        if host == "cdn.nba.com":
            games = {"0022600200": TIP, "0022600050": DAYLIGHT_TIP}
            listed = [
                {"gameId": game, "gameDateTimeUTC": f"{tip:%Y-%m-%dT%H:%M:%SZ}"}
                for game, tip in games.items()
            ]
            return Response(payload={"games": listed})
        if host == "ak-static.cms.nba.com":
            name = REPORT_NAME.search(path)
            assert name, path
            day, minutes = date.fromisoformat(name[1]), name[3]
            in_break = ALL_STAR_BREAK[0] <= day <= ALL_STAR_BREAK[1]
            named_right = (
                (minutes in ("00", "15", "30", "45")) if day >= QUARTER_HOURS_FROM else minutes is None
            )
            return Response(200 if named_right and not in_break else 403)
        if host == "stats.nba.com" and "daily_lineups" in path:
            day = datetime.strptime(path[-13:-5], "%Y%m%d").date()
            if day.year == 2022:
                raise requests.TooManyRedirects("Exceeded 5 redirects.")
            return Response(payload=lineups_file(day))
        if host == "stats.nba.com":
            old = parameters["GameID"].startswith("00221")
            empty = path.endswith("boxscorehustlev2") and parameters["GameID"] == "0022100001"
            return Response(payload=box_score(numbers=not empty, broadcasters=not old))
        assert host == "api.the-odds-api.com" and parameters.pop("apiKey") == FAKE_KEY
        charged = 0 if path.endswith("events") else 30 if "historical" in path else 3
        events = [{"id": "a", "bookmakers": [{"key": "pinnacle"}, {"key": "fanduel"}]}]
        usage = {"x-requests-last": str(charged), "x-requests-remaining": "500", "x-requests-used": "0"}
        return Response(
            payload={"timestamp": "t", "data": events} if "historical" in path else events, headers=usage
        )


@pytest.fixture
def hosts(monkeypatch: pytest.MonkeyPatch) -> Hosts:
    monkeypatch.setattr(fetch, "PACE", {})
    monkeypatch.setattr(fetch, "DEFAULT_PACE", 0.0)
    return Hosts()


def fetcher_for(folder: Path, hosts: Hosts, secret: str | None = None) -> fetch.Fetcher:
    fetcher = fetch.Fetcher(folder, secret=secret)
    fetcher.session = hosts  # type: ignore[assignment]
    return fetcher


def test_the_feed_check_finds_the_first_season_served(tmp_path: Path, hosts: Hosts) -> None:
    result = sections.probe_feed(fetcher_for(tmp_path, hosts))

    assert result["first_season"] == "2017-18"
    assert not result["partly_served"]
    assert result["whole_game"]["last_action"] == "game end"
    # Two existence checks a season back to the first season that isn't served, and one whole game. The
    # first file found missing is checked a second way, in case the host refuses HEAD requests.
    assert [method for method, _ in hosts.calls] == ["HEAD"] * 7 + ["GET", "HEAD", "GET"]


def test_the_foul_check_closes_in_on_the_game_where_zones_begin(tmp_path: Path, hosts: Hosts) -> None:
    result = sections.probe_fouls(fetcher_for(tmp_path, hosts))

    last, first = result["last_without"], result["first_with"]
    assert (last["season"], first["season"]) == ("2023-24", "2023-24")
    assert last["game"] < ZONES_FROM[1] <= first["game"] <= last["game"] + 15
    assert (first["fouls"], first["with_zone"], first["with_coordinates"], first["with_official"]) == (
        40,
        40,
        0,
        40,
    )
    assert len(hosts.calls) <= 17


def test_the_injury_check_finds_the_change_the_counts_and_the_gap(tmp_path: Path, hosts: Hosts) -> None:
    result = sections.probe_injuries(fetcher_for(tmp_path, hosts), TODAY)

    assert result["first_quarter_hour_day"] == result["first_day_named_with_minutes"] == "2025-12-22"
    assert [(day["day"], day["reports"]) for day in result["reports_in_a_day"]] == [
        ("2025-12-21", 24),
        ("2025-12-22", 96),
        (YESTERDAY.isoformat(), 96),
    ]
    seasons = {season["season"]: season for season in result["seasons"]}
    assert seasons["2021-22"]["missing"] == [
        {"day": "2022-02-18", "days_around_with_a_report": ["2022-02-15", "2022-02-16"]}
    ]
    assert all(not season["missing"] for label, season in seasons.items() if label != "2021-22")
    assert [method for method, _ in hosts.calls].count("GET") == 1  # the one check of a missing file


def test_a_host_that_refuses_head_requests_is_asked_for_first_bytes(tmp_path: Path, hosts: Hosts) -> None:
    def refuses_head(method: str, url: str, **options: Any) -> Response:
        hosts.calls.append((method, url))
        return Response(206 if method == "GET" and "2019" in url else 403)

    hosts.request = refuses_head  # type: ignore[method-assign]
    fetcher = fetcher_for(tmp_path, hosts)

    assert [fetcher.exists(f"https://cdn.nba.com/{year}.json") for year in (2019, 2019, 2015)] == [
        200,
        200,
        403,
    ]
    assert [method for method, _ in hosts.calls] == ["HEAD", "GET", "GET"]


def test_the_injury_check_stops_when_a_known_report_is_missing(tmp_path: Path, hosts: Hosts) -> None:
    hosts.request = lambda method, url, **options: Response(403)  # type: ignore[method-assign]

    result = sections.probe_injuries(fetcher_for(tmp_path, hosts), TODAY)

    assert "known to exist" in result["error"]


def test_the_lineups_check_reads_the_stamps_as_eastern(tmp_path: Path, hosts: Hosts) -> None:
    result = sections.probe_lineups(fetcher_for(tmp_path, hosts), TODAY)

    # Read as Eastern, the stamps are 35 minutes before the tip in November and in October. Read as UTC,
    # they move an hour when the clocks change, which rules UTC out.
    assert result["time_zone"]["verdict"].startswith(
        "Eastern: the typical stamp is 35 minutes before the tip"
    )
    assert result["time_zone"]["median_minutes_after_tip"] == {
        "UTC": {"daylight": -275, "standard": -335},
        "Eastern": {"daylight": -35, "standard": -35},
    }
    assert result["stamps"][-1] == {
        "day": "2026-10-28",
        "team": "0022600050 PHI",
        "tip_eastern": "07:30 PM",
        "stamp": "2026-10-28T18:55:00",
        "minutes_after_tip": {"UTC": -275, "Eastern": -35},
    }
    files = {file["day"]: file for file in result["files"]}
    assert files[TODAY.isoformat()]["teams_expected"] == 2
    assert files[YESTERDAY.isoformat()]["teams_confirmed"] == 2
    # A redirect that goes in a circle is an answer, and it doesn't stop the check or get asked twice.
    assert files["2022-01-15"]["status"] == fetch.REDIRECT_LOOP
    assert [url for _, url in hosts.calls].count(sections.LINEUPS.format(date(2022, 1, 15))) == 1
    assert files["2026-01-15"]["roster_statuses"] == {"": 10, "Inactive": 2}


def test_the_stats_check_names_the_endpoint_that_serves_empty_numbers(tmp_path: Path, hosts: Hosts) -> None:
    result = sections.probe_stats(fetcher_for(tmp_path, hosts))

    assert {row["endpoint"] for row in result["endpoints"] if not row["in_full"]} == {"BoxScoreHustleV2"}
    hustle = next(row for row in result["endpoints"] if row["endpoint"] == "BoxScoreHustleV2")
    assert hustle["games"][0]["empty_lists"] == [
        "boxScore.awayTeam.players with numbers",
        "boxScore.homeTeam.players with numbers",
    ]
    # A list that is empty for reasons of the game, not the season, is reported and doesn't count.
    assert hustle["games"][1]["in_full"]
    assert hustle["games"][1]["empty_lists_that_vary_by_game"] == [
        "boxScore.broadcasters.nationalBroadcasters"
    ]
    assert len(hosts.calls) == 28


def test_the_odds_check_compares_each_charge_and_never_writes_the_key(tmp_path: Path, hosts: Hosts) -> None:
    result = sections.probe_odds(fetcher_for(tmp_path, hosts, secret=FAKE_KEY))

    assert [(call["documented"], call["charged"]) for call in result["calls"]] == [(0, 0), (3, 3), (30, 30)]
    assert result["calls"][2]["books"] == {"fanduel": 1, "pinnacle": 1}
    kept = [file for file in tmp_path.rglob("*") if file.is_file()]
    assert kept and not any(FAKE_KEY.encode() in _contents(file) for file in kept)


def test_the_odds_check_spends_nothing_when_the_account_is_short(tmp_path: Path, hosts: Hosts) -> None:
    short = {"x-requests-last": "0", "x-requests-remaining": "20"}
    hosts.request = lambda method, url, **options: Response(payload=[], headers=short)  # type: ignore[method-assign]

    result = sections.probe_odds(fetcher_for(tmp_path, hosts, secret=FAKE_KEY))

    assert len(result["calls"]) == 1 and "33 credits" in result["stopped"]


def test_a_second_run_asks_for_nothing(tmp_path: Path, hosts: Hosts) -> None:
    first = sections.probe_odds(fetcher_for(tmp_path, hosts, secret=FAKE_KEY))
    sections.probe_feed(fetcher_for(tmp_path, hosts))
    asked = len(hosts.calls)

    again = fetcher_for(tmp_path, hosts, secret=FAKE_KEY)
    assert sections.probe_odds(again) == first
    sections.probe_feed(again)

    assert len(hosts.calls) == asked and again.made == {}


def test_a_failed_request_is_tried_once_more_then_stops(
    tmp_path: Path, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    hosts.request = lambda method, url, **options: Response(503)  # type: ignore[method-assign]
    fetcher = fetcher_for(tmp_path, hosts)

    with pytest.raises(fetch.FetchFailedError, match="status 503"):
        fetcher.get("https://stats.nba.com/stats/playbyplayv3")

    assert fetcher.made == {"stats.nba.com": 2}
    assert not (tmp_path / "calls.json").exists()


def test_the_report_covers_every_check_and_says_what_was_not_run(tmp_path: Path, hosts: Hosts) -> None:
    fetcher = fetcher_for(tmp_path, hosts, secret=FAKE_KEY)
    results = {
        "feed": sections.probe_feed(fetcher),
        "fouls": sections.probe_fouls(fetcher),
        "injuries": sections.probe_injuries(fetcher, TODAY),
        "lineups": sections.probe_lineups(fetcher, TODAY),
        "stats": {"failed": "stats.nba.com failed 3 times in a row"},
        "odds": sections.probe_odds(fetcher),
    }

    text = report.build(json.loads(json.dumps(results, default=str)))

    assert "First season served: **2017-18**" in text
    assert "Zones begin in **2023-24**" in text
    assert "2022-02-18 (reports on days around it: 2022-02-15, 2022-02-16)" in text
    assert "| historical game lines | 200 | 30 | 30 | yes |" in text
    assert "Stopped early and can be run again: stats.nba.com failed" in text
    assert text.count(report.NOT_RUN) == 1  # the day-long lineups watch


def test_the_watch_polls_faster_in_the_hour_before_a_tip() -> None:
    quiet = TIP - timedelta(hours=3)
    assert watch.next_poll(quiet, [TIP]) == quiet + timedelta(minutes=watch.REST_OF_DAY)
    # A slow poll never runs past the start of the hour before a tip.
    nearly = TIP - timedelta(minutes=65)
    assert watch.next_poll(nearly, [TIP]) == TIP - timedelta(hours=1)
    assert watch.next_poll(TIP - timedelta(minutes=30), [TIP]) == TIP - timedelta(minutes=28)


def test_the_watch_keeps_each_new_copy_until_the_last_tip(
    tmp_path: Path, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Clock(datetime):
        current = TIP - timedelta(hours=9)

        @classmethod
        def now(cls, tz: Any = None) -> "Clock":
            return cls.current  # type: ignore[return-value]

    def sleep(seconds: float) -> None:
        Clock.current += timedelta(seconds=seconds)

    def lineups(method: str, url: str, **options: Any) -> Response:
        hosts.calls.append((method, url))
        if Clock.current < TIP - timedelta(hours=8):
            return Response(404)
        if TIP - timedelta(hours=4) <= Clock.current < TIP - timedelta(hours=3):
            return Response(503)
        return Response(
            payload=lineups_file(TODAY if Clock.current < TIP - timedelta(minutes=33) else YESTERDAY)
        )

    monkeypatch.setattr(watch, "datetime", Clock)
    monkeypatch.setattr("time.sleep", sleep)
    hosts.request = lineups  # type: ignore[method-assign]

    watch.watch(fetcher_for(tmp_path, hosts), tmp_path, YESTERDAY, [TIP])
    summary = watch.summarize(tmp_path, YESTERDAY, {"0022600200": TIP})

    assert Clock.current > TIP + timedelta(minutes=5)
    # Every 10 minutes for eight hours, every 2 for the hour before the tip, and to 5 minutes after it.
    assert 80 <= summary["polls"] <= 90
    assert summary["copies"] == 2
    assert summary["failed_polls"] >= 3
    assert summary["file_first_served"] == "2026-11-17 11:30 AM"
    assert summary["expected_minutes_before_tip"]["median"] == 480
    assert summary["confirmed_minutes_before_tip"]["median"] in (31, 32)


def test_the_watch_summary_says_when_each_version_first_appeared(tmp_path: Path) -> None:
    copies = watch.copies_folder(tmp_path, YESTERDAY)
    copies.mkdir(parents=True)
    seen = {
        TIP - timedelta(hours=8): lineups_file(TODAY),
        TIP - timedelta(minutes=32): lineups_file(YESTERDAY),
    }
    for at, payload in seen.items():
        (copies / f"{at.strftime(watch.NAME)}.json.gz").write_bytes(
            gzip.compress(json.dumps(payload).encode())
        )
    polls = [
        {"at": (TIP - timedelta(hours=9)).isoformat(), "status": 404},
        {"at": min(seen).isoformat(), "status": 200},
    ]
    (copies / "polls.jsonl").write_text("\n".join(json.dumps(poll) for poll in polls) + "\n")

    summary = watch.summarize(tmp_path, YESTERDAY, {"0022600200": TIP})

    assert summary["file_first_served"] == "2026-11-17 11:30 AM"
    assert summary["expected_minutes_before_tip"] == {"least": 480, "median": 480, "most": 480, "teams": 2}
    assert summary["confirmed_minutes_before_tip"]["median"] == 32
    assert summary["time_zone_from_fetch_times"]["verdict"].startswith(
        "Eastern: the typical confirmed stamp is 3 "
    )
    assert "| 0022600200 BOS | 2026-11-17 07:30 PM |" in report.build({"lineups_watch": summary})


def test_report_names_carry_minutes_only_in_the_new_form() -> None:
    day = date(2025, 12, 24)
    assert analysis.report_url(day, 17, with_minutes=False).endswith("Injury-Report_2025-12-24_05PM.pdf")
    assert analysis.report_url(day, 15, 45, with_minutes=True).endswith(
        "Injury-Report_2025-12-24_03_45PM.pdf"
    )
    assert analysis.report_url(day, 0, with_minutes=False).endswith("_12AM.pdf")
    assert [day.isoformat() for day in analysis.weekly_days(date(2021, 10, 19), date(2021, 11, 5))] == [
        "2021-10-22",
        "2021-10-29",
        "2021-11-05",
    ]


def test_the_time_zone_needs_both_sides_of_a_clock_change() -> None:
    winter = ("2026-11-17T22:30:00", TIP)  # two hours before the tip as UTC, three hours after as Eastern
    assert analysis.clock_change_zone([winter])["verdict"].startswith(
        "Not settled: it takes confirmed lineups"
    )
    as_utc = analysis.clock_change_zone([winter, ("2026-10-28T21:30:00", DAYLIGHT_TIP)])
    assert as_utc["verdict"].startswith("UTC: the typical stamp is 120 minutes before the tip")
    as_eastern = analysis.clock_change_zone([winter, ("2026-10-28T22:30:00", DAYLIGHT_TIP)])
    assert as_eastern["verdict"].startswith("Eastern: the typical stamp is 180 minutes after the tip")


def test_the_time_zone_measured_on_the_mac_is_eastern() -> None:
    # One team from each game of the two finished days the probe read on November 17, 2026: the stamp in
    # the lineups file, and the scheduled tip in Eastern time.
    measured = {
        date(2026, 11, 16): [
            ("2026-11-16T23:53:00", "19:00"),
            ("2026-11-16T22:38:00", "19:00"),
            ("2026-11-16T23:11:00", "19:00"),
            ("2026-11-16T23:19:00", "19:30"),
            ("2026-11-16T22:42:00", "19:30"),
            ("2026-11-16T23:33:00", "20:00"),
            ("2026-11-16T23:01:00", "20:00"),
            ("2026-11-16T23:45:00", "21:00"),
        ],
        date(2026, 10, 28): [
            ("2026-10-28T23:22:00", "19:00"),
            ("2026-10-28T22:28:00", "19:00"),
            ("2026-10-28T21:49:00", "19:00"),
            ("2026-10-28T22:54:00", "19:00"),
            ("2026-10-29T00:16:00", "19:30"),
            ("2026-10-28T23:36:00", "20:00"),
            ("2026-10-29T00:14:00", "20:00"),
            ("2026-10-29T00:26:00", "20:00"),
            ("2026-10-28T23:30:00", "20:00"),
            ("2026-10-29T01:00:00", "21:00"),
            ("2026-10-29T00:18:00", "21:30"),
            ("2026-10-29T01:26:00", "22:30"),
        ],
    }
    pairs = [
        (stamp, datetime.combine(day, datetime.strptime(tip, "%H:%M").time(), tzinfo=analysis.EASTERN))
        for day, games in measured.items()
        for stamp, tip in games
    ]

    zone = analysis.clock_change_zone(pairs)

    # Read as Eastern the stamps sit the same distance after the tip on both days. Read as UTC they move
    # by about the hour the clocks changed.
    assert zone["verdict"].startswith("Eastern: the typical stamp is 216 minutes after the tip")
    assert zone["median_minutes_after_tip"] == {
        "UTC": {"daylight": -15, "standard": -84},
        "Eastern": {"daylight": 225, "standard": 216},
    }
    assert zone["least_and_most_minutes_after_tip"]["Eastern"] == {
        "daylight": [168, 286],
        "standard": [165, 293],
    }


def test_the_time_zone_is_left_open_when_neither_reading_fits() -> None:
    # A stamp four hours after the tip is not a confirmed lineup's stamp under either reading.
    late = (TIP + timedelta(hours=4)).replace(tzinfo=None).isoformat()
    assert analysis.stamp_zone([(late, TIP)])["verdict"].startswith("Not settled")
    assert analysis.stamp_zone([])["verdict"].startswith("Not measured")
    assert (
        analysis.stamp_zone([("2026-11-17T23:55:00Z", TIP)])["verdict"]
        == "The stamps name their own time zone."
    )


def test_game_ids_and_documented_credits() -> None:
    assert analysis.game_id(2021, 615) == "0022100615"
    assert analysis.game_id(2021, 406, kind=4) == "0042100406"
    assert analysis.expected_credits(3, 10, historical=False) == 3
    assert analysis.expected_credits(3, 10, historical=True) == 30
    assert analysis.expected_credits(3, 11, historical=False) == 6


def _contents(file: Path) -> bytes:
    data = file.read_bytes()
    return gzip.decompress(data) if file.suffix == ".gz" else data
