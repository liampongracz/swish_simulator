"""The reference probe, run against a stand-in for stats.nba.com. No test here calls the real host."""

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from nba_api.stats.static import teams as static_teams

from scripts.probe_c1 import fetch
from scripts.probe_r1 import report, sections

TEAMS = {team["id"]: team["abbreviation"] for team in static_teams.get_teams()}
# The stand-in serves a season as it stood at its end: a traded player is on his last team only, and a
# coach who was let go is gone.
DONCIC, DAVIS, WAIVED = 1629029, 203076, 999
HEAD_COACHES = {"SAC": "Doug Christie", "MEM": "Tuomas Iisalo", "DEN": "David Adelman"}


class Response:
    def __init__(self, status: int = 200, payload: Any = None) -> None:
        self.status_code = status
        self.content = b"" if payload is None else json.dumps(payload).encode()
        self.headers: dict[str, str] = {}


def table(name: str, rows: list[dict[str, Any]], headers: list[str] | None = None) -> dict[str, Any]:
    headers = headers or (list(rows[0]) if rows else [])
    return {"name": name, "headers": headers, "rowSet": [[row.get(key) for key in headers] for row in rows]}


def roster(team: str, season: str) -> dict[str, Any]:
    number = sorted(TEAMS.values()).index(team)
    players = [
        {
            "PLAYER": f"Player {number} {index}",
            "PLAYER_ID": 1000 + number * 10 + index,
            "POSITION": "G",
            "HEIGHT": "6-5",
            "WEIGHT": "200",
            "BIRTH_DATE": "JAN 01, 1999",
            "EXP": "R" if index else "4",
            "HOW_ACQUIRED": None if season < "2020" else "Signed",
        }
        for index in range(2)
    ]
    if team == "LAL":
        players.append({**players[0], "PLAYER": "Luka Dončić", "PLAYER_ID": DONCIC})
    if team == "DAL":
        players.append({**players[0], "PLAYER": "Anthony Davis", "PLAYER_ID": DAVIS})
    coaches = [
        {
            "COACH_NAME": HEAD_COACHES.get(team, f"Coach {team}"),
            "COACH_TYPE": "Head Coach",
            "IS_ASSISTANT": 1,
        },
        {"COACH_NAME": f"Helper {team}", "COACH_TYPE": "Assistant Coach", "IS_ASSISTANT": 2},
    ]
    return {"resultSets": [table("CommonTeamRoster", players), table("Coaches", coaches)]}


class StatsHost:
    """Stands in for requests.Session, and answers as stats.nba.com is guessed to."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def request(self, method: str, url: str, **options: Any) -> Response:
        parameters = dict(options["params"])
        endpoint = urlsplit(url).path.rsplit("/", 1)[-1]
        self.calls.append((endpoint, parameters))
        if endpoint == "commonteamroster":
            return Response(payload=roster(TEAMS[int(parameters["TeamID"])], parameters["Season"]))
        if endpoint == "leaguedashplayerstats":
            played = [
                {"PLAYER_ID": 1000 + team * 10, "PLAYER_NAME": f"Player {team} 0", "AGE": 25.0, "GP": 70}
                for team in range(30)
            ]
            played += [
                {"PLAYER_ID": DONCIC, "PLAYER_NAME": "Luka Dončić", "AGE": 26.0, "GP": 50},
                {"PLAYER_ID": WAIVED, "PLAYER_NAME": "Waived In March", "AGE": 30.0, "GP": 12},
            ]
            return Response(payload={"resultSets": [table("LeagueDashPlayerStats", played)]})
        if endpoint == "drafthistory":
            picks = [
                {"PERSON_ID": year * 100 + pick, "SEASON": str(year), "OVERALL_PICK": pick}
                for year in range(1947, 2027)
                for pick in (1, 2)
            ]
            return Response(payload={"resultSets": [table("DraftHistory", picks)]})
        if endpoint == "draftcombinestats":
            measured = [
                {
                    "PLAYER_ID": 1,
                    "HEIGHT_WO_SHOES": 77.5,
                    "WEIGHT": "210",
                    "WINGSPAN": 82.0,
                    "STANDING_REACH": 102.5,
                },
                {
                    "PLAYER_ID": 2,
                    "HEIGHT_WO_SHOES": 80.0,
                    "WEIGHT": "225",
                    "WINGSPAN": None,
                    "STANDING_REACH": None,
                },
            ]
            rows = [] if parameters["SeasonYear"] == sections.CURRENT_SEASON else measured
            return Response(payload={"resultSets": [table("DraftCombineStats", rows, list(measured[0]))]})
        if endpoint == "draftcombineplayeranthro":
            rows = [{"PLAYER_ID": 1, "HEIGHT_WO_SHOES": 77.5, "WEIGHT": "210", "WINGSPAN": 82.0}]
            return Response(payload={"resultSets": [table("Results", rows)]})
        if endpoint == "playerindex":
            people = [
                {"PERSON_ID": DONCIC, "POSITION": "G", "HEIGHT": "6-7", "WEIGHT": "230", "DRAFT_YEAR": 2018},
                {"PERSON_ID": WAIVED, "POSITION": "F", "HEIGHT": "6-8", "WEIGHT": "", "DRAFT_YEAR": None},
            ]
            return Response(
                payload={"resultSets": [table("PlayerIndex", people[: 2 if parameters["Historical"] else 1])]}
            )
        if endpoint == "commonallplayers":
            people = [{"PERSON_ID": player, "FROM_YEAR": "2018", "TO_YEAR": "2026"} for player in range(5000)]
            return Response(payload={"resultSets": [table("CommonAllPlayers", people)]})
        assert endpoint == "commonplayerinfo" and parameters["PlayerID"] == str(DONCIC), endpoint
        one = {"DISPLAY_FIRST_LAST": "Luka Dončić", "BIRTHDATE": "1999-02-28T00:00:00", "HEIGHT": "6-7"}
        return Response(payload={"resultSets": [table("CommonPlayerInfo", [one])]})


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> StatsHost:
    monkeypatch.setattr(fetch, "PACE", {})
    monkeypatch.setattr(fetch, "DEFAULT_PACE", 0.0)
    return StatsHost()


def fetcher_for(folder: Path, host: StatsHost) -> fetch.Fetcher:
    fetcher = fetch.Fetcher(folder)
    fetcher.session = host  # type: ignore[assignment]
    return fetcher


def test_the_roster_check_tells_a_season_end_snapshot_from_a_list_of_everyone(
    tmp_path: Path, host: StatsHost
) -> None:
    result = sections.probe_rosters(fetcher_for(tmp_path, host))

    assert (result["statuses"], result["players"], result["rows"]) == ({200: 30}, 62, 62)
    assert result["on_two_or_more"] == []
    # A traded player is named with an accent on the roster and without one here.
    assert result["traded"]["Luka Doncic"] == {"left": "DAL", "joined": "LAL", "listed_on": ["LAL"]}
    assert result["traded"]["Anthony Davis"]["listed_on"] == ["DAL"]
    assert result["traded"]["Jimmy Butler"]["listed_on"] == []
    assert result["coach_changes"]["SAC"]["Mike Brown"] == "not listed"
    assert result["coach_changes"]["SAC"]["Doug Christie"] == "Doug Christie (Head Coach)"
    assert result["coach_changes"]["DEN"]["all"] == [
        "David Adelman (Head Coach)",
        "Helper DEN (Assistant Coach)",
    ]
    assert result["teams_by_head_coaches_listed"] == {"1": 30}
    # One player who played is on no roster, and one on each roster never played.
    assert (result["played"], result["played_not_listed"]) == (32, 1)
    assert result["played_not_listed_examples"] == ["Waived In March"]
    assert result["listed_not_played"] == 31
    assert result["filled"]["BIRTH_DATE"] == "62 of 62" and result["filled"]["HOW_ACQUIRED"] == "62 of 62"
    assert [endpoint for endpoint, _ in host.calls] == ["commonteamroster"] * 30 + ["leaguedashplayerstats"]


def test_the_seasons_check_reads_one_team_back_through_the_years(tmp_path: Path, host: StatsHost) -> None:
    result = sections.probe_seasons(fetcher_for(tmp_path, host))

    assert [row["season"] for row in result["seasons"]] == list(sections.ONE_TEAM_SEASONS)
    oldest = result["seasons"][0]
    assert (oldest["status"], oldest["players"], oldest["head_coaches"]) == (200, 3, ["Coach LAL"])
    assert oldest["filled"]["HOW_ACQUIRED"] == "0 of 3" and oldest["filled"]["HEIGHT"] == "3 of 3"
    assert {parameters["TeamID"] for _, parameters in host.calls} == {"1610612747"}


def test_the_draft_check_counts_the_picks_and_what_the_combine_measured(
    tmp_path: Path, host: StatsHost
) -> None:
    result = sections.probe_draft(fetcher_for(tmp_path, host))

    assert (result["picks"], result["first_year"], result["last_year"]) == (160, "1947", "2026")
    assert result["picks_by_recent_year"] == {"2023": 2, "2024": 2, "2025": 2, "2026": 2}
    assert [row["players"] for row in result["combine"]] == [2, 2, 2, 2, 2, 2, 0]
    assert result["combine"][0]["filled"]["WINGSPAN"] == "1 of 2"
    # A season with no players still says which columns the call has, from an earlier season.
    assert result["combine"][-1]["filled"]["WINGSPAN"] == "no such column"
    assert "WINGSPAN" in result["combine_shape"]["columns"]
    assert result["anthro"][0]["filled"]["STANDING_REACH"] == "no such column"


def test_the_players_check_compares_the_calls_that_list_many_players(tmp_path: Path, host: StatsHost) -> None:
    result = sections.probe_players(fetcher_for(tmp_path, host))

    assert (result["index_players"], result["index_without_historical_players"]) == (2, 1)
    assert (
        result["index_filled"]["WEIGHT"] == "1 of 2"
        and result["index_filled"]["BIRTHDATE"] == "no such column"
    )
    assert (result["played"], result["played_and_in_index"]) == (32, 2)
    assert result["all_players"] == 5000
    assert (
        result["one_player"]["BIRTHDATE"] == "1999-02-28T00:00:00" and result["one_player"]["WEIGHT"] is None
    )
    assert [row["players"] for row in result["totals"]] == [32, 32]


def test_a_whole_run_makes_the_planned_requests_once_and_the_page_shows_each_check(
    tmp_path: Path, host: StatsHost
) -> None:
    fetcher = fetcher_for(tmp_path, host)
    results = {
        "rosters": sections.probe_rosters(fetcher),
        "seasons": sections.probe_seasons(fetcher),
        "draft": sections.probe_draft(fetcher),
        "players": sections.probe_players(fetcher),
    }
    assert len(host.calls) == sections.calls_planned() == 50

    page = report.build(json.loads(json.dumps(results)))
    assert "| Luka Doncic | DAL | LAL | LAL |" in page
    assert "| Jimmy Butler | MIA | GSW | no roster |" in page
    assert "- **SAC:** Mike Brown: not listed. Doug Christie: Doug Christie (Head Coach)." in page
    assert "- **Played that season but on no roster:** 1 of 32, such as Waived In March." in page
    assert "| LAL 2010-11 | 200 | 3 | 2 | Coach LAL |" in page
    assert "160 picks from 1947 to 2026" in page
    assert "| 2026-27 | 200 | 0 |" in page

    # A second run reads what was kept and asks for nothing.
    again = fetcher_for(tmp_path, host)
    sections.probe_rosters(again)
    assert len(host.calls) == 50 and again.made == {}
    assert "Not measured yet." in report.build({}) and "Stopped early" in report.build(
        {"draft": {"failed": "x"}}
    )
