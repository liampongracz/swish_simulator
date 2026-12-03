"""Matching team names: every name a source uses maps to a team through the seed file, and a name it
lacks maps to nothing."""

import json
from pathlib import Path

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames, clean
from tests.parsers.helpers import SCHEDULE_2023, SCHEDULE_2026, database, raw, rows, team_names

LAKERS, CLIPPERS, SIXERS = 1610612747, 1610612746, 1610612755


def test_a_name_is_cleaned_of_case_accents_and_punctuation() -> None:
    assert clean("Luka Dončić") == "luka doncic"
    assert clean("  L.A.  Clippers ") == clean("LA Clippers") == "la clippers"
    assert clean("Karl-Anthony Towns") == clean("Karl Anthony Towns")
    assert clean("Shaquille O'Neal") == clean("Shaquille O" + chr(0x2019) + "Neal") == "shaquille oneal"
    assert clean("P.J. Tucker") == clean("PJ Tucker")
    assert clean("Philadelphia 76ers") == "philadelphia 76ers"


def test_the_seed_file_gives_every_team_its_code_its_full_name_and_its_nickname(home: Path) -> None:
    paths = database(home)
    names = team_names(paths)
    teams = rows(paths, "SELECT team_id, abbreviation, city, name FROM ref.teams")
    assert len(teams) == len(names.team_ids) == 30
    for team_id, code, city, name in teams:
        for written in (code, code.lower(), f"{city} {name}", name):
            assert names.team_id("any source", written) == team_id, written
    assert names.team_id("odds_api", "Los Angeles Clippers") == CLIPPERS
    assert names.team_id("nba_injury", "L.A. Lakers") == LAKERS
    assert names.team_id("nba_live", "sixers") == SIXERS
    # Two teams share Los Angeles, so the city alone is neither.
    assert names.team_id("odds_api", "Los Angeles") is None
    assert names.team_id("odds_api", "Seattle SuperSonics") is None
    assert names.team_id("odds_api", "") is None


def test_every_team_name_in_the_saved_files_of_each_source_maps_to_a_team(home: Path) -> None:
    names = team_names(database(home))

    # The Odds API names teams in full, live and in its history.
    odds = json.loads(raw("odds_api/odds_20261117"))
    past = json.loads(raw("odds_api/historical_odds_20231213"))["data"]
    for game in [*odds, *past]:
        home_id, away_id = (
            names.team_id("odds_api", game["home_team"]),
            names.team_id("odds_api", game["away_team"]),
        )
        assert home_id is not None and away_id is not None and home_id != away_id, game["home_team"]

    # The lineups file gives each team's ID with its code.
    lineups = json.loads(raw("nba_lineups/daily_lineups_20261117"))
    for game in lineups["games"]:
        for side in ("homeTeam", "awayTeam"):
            team = game[side]
            assert names.team_id("nba_lineups", team["teamAbbreviation"]) == team["teamId"]

    # The schedule gives the ID with a code, a city, a nickname and a short name for links.
    seen = set()
    for name in (SCHEDULE_2023, SCHEDULE_2026):
        for day in json.loads(raw(name))["leagueSchedule"]["gameDates"]:
            for game in day["games"]:
                for team in (game["homeTeam"], game["awayTeam"]):
                    if team["teamId"] not in names.team_ids:
                        continue
                    seen.add(team["teamId"])
                    full = f"{team['teamCity']} {team['teamName']}"
                    for written in (team["teamTricode"], full, team["teamName"], team["teamSlug"]):
                        assert names.team_id("nba_live", written) == team["teamId"], written
    assert len(seen) == 30


def test_a_line_for_one_source_wins_over_the_line_for_all() -> None:
    names = TeamNames.of([1, 2], [("all", "Lions", 1), ("espn", "Lions", 2), ("all", "Tigers", 2)])
    assert names.team_id("espn", "lions") == 2
    assert names.team_id("odds_api", "LIONS") == 1
    assert names.team_id("espn", "Tigers") == 2


def test_a_name_given_to_two_teams_or_to_no_team_is_refused() -> None:
    with pytest.raises(ParserError, match='gives "LA Lions" to two teams, 1 and 2'):
        TeamNames.of([1, 2], [("all", "L.A. Lions", 1), ("all", "LA Lions", 2)])
    with pytest.raises(ParserError, match=r"team 3, which isn't in ref\.teams"):
        TeamNames.of([1, 2], [("all", "Bears", 3)])
    # The same line twice is only untidy.
    assert TeamNames.of([1], [("all", "Lions", 1), ("all", "lions", 1)]).team_id("x", "Lions") == 1
