"""Matching names: every name a source uses for a team maps to it through the seed file, and a name it
lacks maps to nothing. A player's name maps to the one player it fits among those it could mean."""

import json
from pathlib import Path

import pytest

from swish.common import first_name_first
from swish.parsers.errors import ParserError
from swish.parsers.names import (
    EXACT,
    MANUAL,
    SHORTENED,
    FoundPlayer,
    PlayerNames,
    TeamNames,
    clean,
    without_suffix,
)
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


# Players. Each is a real player with the NBA's ID for him and his name in the player index.

JALEN_GREEN, JEFF_GREEN, KEVIN_DURANT, JABARI_SMITH, JALEN_SMITH = 1630224, 201145, 201142, 1631095, 1630188
CODY_MARTIN, CALEB_MARTIN, KJ_MARTIN, NIC_CLAXTON, BUB_CARRINGTON = (
    1628998,
    1628997,
    1630231,
    1629651,
    1642267,
)
FRANZ_WAGNER, MORITZ_WAGNER, JALEN_JOHNSON, TRAE_YOUNG, THADDEUS_YOUNG = (
    1630532,
    1629021,
    1630552,
    1629027,
    201152,
)
EMONI_BATES, JAREN_JACKSON, GG_JACKSON, DAVID_JONES_GARCIA = 1641734, 1628991, 1641713, 1642357
PLAYERS = {
    JALEN_GREEN: "Jalen Green",
    JEFF_GREEN: "Jeff Green",
    KEVIN_DURANT: "Kevin Durant",
    JABARI_SMITH: "Jabari Smith Jr.",
    JALEN_SMITH: "Jalen Smith",
    CODY_MARTIN: "Cody Martin",
    CALEB_MARTIN: "Caleb Martin",
    KJ_MARTIN: "KJ Martin",
    NIC_CLAXTON: "Nic Claxton",
    BUB_CARRINGTON: "Bub Carrington",
    FRANZ_WAGNER: "Franz Wagner",
    MORITZ_WAGNER: "Moritz Wagner",
    JALEN_JOHNSON: "Jalen Johnson",
    TRAE_YOUNG: "Trae Young",
    THADDEUS_YOUNG: "Thaddeus Young",
    EMONI_BATES: "Emoni Bates",
    JAREN_JACKSON: "Jaren Jackson Jr.",
    GG_JACKSON: "GG Jackson",
    DAVID_JONES_GARCIA: "David Jones Garcia",
}
# Lines of the seed file, as it has them.
OTHER_NAMES = [
    ("all", "Nicolas Claxton", NIC_CLAXTON),
    ("all", "Kenyon Martin Jr.", KJ_MARTIN),
    ("all", "Gregory Jackson II", GG_JACKSON),
    ("all", "David Jones", DAVID_JONES_GARCIA),
]
EVERYONE = frozenset(PLAYERS)


def player_names(other_names: list[tuple[str, str, int]] | None = None) -> PlayerNames:
    return PlayerNames.of(PLAYERS.items(), OTHER_NAMES if other_names is None else other_names)


def test_a_suffix_is_set_aside() -> None:
    assert (
        without_suffix(clean("Jabari Smith Jr."))
        == without_suffix(clean("Jabari Smith Jr"))
        == "jabari smith"
    )
    assert without_suffix(clean("Ronald Holland II")) == "ronald holland"
    assert without_suffix(clean("Ernest Udeh, Jr.")) == "ernest udeh"
    assert without_suffix(clean("Kevin Durant")) == "kevin durant"
    # A name is never left empty.
    assert without_suffix("jr") == "jr"


def test_a_name_printed_last_name_first_is_turned_around() -> None:
    assert first_name_first("VanVleet, Fred") == "Fred VanVleet"
    assert first_name_first("Jones Garcia, David") == "David Jones Garcia"
    assert first_name_first("Nembhard Jr., RJ") == "RJ Nembhard Jr."
    # Some reports print a comma before the suffix too.
    assert first_name_first("Udeh, Jr., Ernest") == "Ernest Udeh, Jr."
    assert first_name_first("Kevin Durant") == "Kevin Durant"


def test_a_name_is_matched_to_the_one_player_it_could_mean_who_has_it() -> None:
    names = player_names()
    assert names.find("odds_api", "Kevin Durant", EVERYONE) == FoundPlayer(KEVIN_DURANT, EXACT)
    assert names.find("odds_api", "kevin  DURANT", {KEVIN_DURANT, JEFF_GREEN}) == FoundPlayer(
        KEVIN_DURANT, EXACT
    )
    # He isn't among the players it could mean, and nobody else has the name.
    assert names.find("odds_api", "Kevin Durant", {JEFF_GREEN, JALEN_GREEN}) is None
    assert names.find("odds_api", "Kevin Durant", ()) is None
    assert names.find("odds_api", "Kevin Love", EVERYONE) is None
    assert names.name(KEVIN_DURANT) == "Kevin Durant" and names.name(1) is None


def test_a_name_fits_with_its_suffix_set_aside_when_the_whole_name_fits_nobody() -> None:
    names = player_names()
    assert names.find("odds_api", "Jabari Smith Jr", EVERYONE) == FoundPlayer(JABARI_SMITH, EXACT)
    assert names.find("odds_api", "Jabari Smith", EVERYONE) == FoundPlayer(JABARI_SMITH, EXACT)
    assert names.find("nba_injury", first_name_first("Smith Jr., Jabari"), EVERYONE) == FoundPlayer(
        JABARI_SMITH, EXACT
    )
    assert names.find("nba_injury", first_name_first("Jackson Jr., Jaren"), EVERYONE) == FoundPlayer(
        JAREN_JACKSON, EXACT
    )
    # A father and a son on one team: the whole name decides, and the bare one fits both.
    both = PlayerNames.of([(1, "Jabari Smith"), (JABARI_SMITH, "Jabari Smith Jr.")], [])
    assert both.find("odds_api", "Jabari Smith Jr.", {1, JABARI_SMITH}) == FoundPlayer(JABARI_SMITH, EXACT)
    assert both.find("odds_api", "Jabari Smith", {1, JABARI_SMITH}) == FoundPlayer(1, EXACT)
    assert both.find("odds_api", "Jabari Smith III", {1, JABARI_SMITH}) is None
    assert both.fits("odds_api", "Jabari Smith III", {1, JABARI_SMITH}) == (EXACT, [1, JABARI_SMITH])


def test_a_line_of_the_seed_file_gives_a_player_another_name() -> None:
    names = player_names()
    assert names.find("odds_api", "Nicolas Claxton", EVERYONE) == FoundPlayer(NIC_CLAXTON, MANUAL)
    assert names.find("nba_injury", first_name_first("Martin Jr., Kenyon"), EVERYONE) == FoundPlayer(
        KJ_MARTIN, MANUAL
    )
    # The suffix is set aside on a line too: the books printed GG Jackson with it and without.
    assert names.find("odds_api", "Gregory Jackson", EVERYONE) == FoundPlayer(GG_JACKSON, MANUAL)
    assert names.find("odds_api", "Gregory Jackson II", EVERYONE) == FoundPlayer(GG_JACKSON, MANUAL)
    # The line counts only where its player could be meant.
    assert names.find("odds_api", "Nicolas Claxton", EVERYONE - {NIC_CLAXTON}) is None
    assert player_names([]).find("odds_api", "Nicolas Claxton", EVERYONE) is None


def test_a_line_for_one_source_is_not_read_for_another() -> None:
    names = player_names([("odds_api", "Nicolas Claxton", NIC_CLAXTON)])
    assert names.find("odds_api", "Nicolas Claxton", EVERYONE) == FoundPlayer(NIC_CLAXTON, MANUAL)
    assert names.find("nba_injury", "Nicolas Claxton", EVERYONE) is None


def test_a_line_wins_over_the_name_itself() -> None:
    # A report printed David Jones for David Jones Garcia. Were there a David Jones too, the line
    # would still decide wherever David Jones Garcia could be meant.
    names = PlayerNames.of([*PLAYERS.items(), (2, "David Jones")], OTHER_NAMES)
    assert names.find("nba_injury", "David Jones", {2, DAVID_JONES_GARCIA}) == FoundPlayer(
        DAVID_JONES_GARCIA, MANUAL
    )
    assert names.find("nba_injury", "David Jones", {2, KEVIN_DURANT}) == FoundPlayer(2, EXACT)


def test_a_first_name_cut_short_fits_the_one_player_with_the_rest_of_the_name() -> None:
    names = player_names()
    rockets = {JALEN_GREEN, JEFF_GREEN, KEVIN_DURANT, JABARI_SMITH}
    assert names.find("odds_api", "K. Durant", rockets) == FoundPlayer(KEVIN_DURANT, SHORTENED)
    assert names.find("odds_api", "K Durant", rockets) == FoundPlayer(KEVIN_DURANT, SHORTENED)
    assert names.find("odds_api", "J. Smith Jr.", rockets) == FoundPlayer(JABARI_SMITH, SHORTENED)
    # A few letters that end in a period are a first name cut short too.
    assert names.find("odds_api", "Co. Martin", EVERYONE) == FoundPlayer(CODY_MARTIN, SHORTENED)
    assert names.find("odds_api", "Ca. Martin", EVERYONE) == FoundPlayer(CALEB_MARTIN, SHORTENED)
    # Two players fit, so nobody is matched.
    assert names.find("odds_api", "J. Green", rockets) is None
    assert names.fits("odds_api", "J. Green", rockets) == (SHORTENED, [JEFF_GREEN, JALEN_GREEN])
    assert names.find("odds_api", "J. Green", rockets - {JEFF_GREEN}) == FoundPlayer(JALEN_GREEN, SHORTENED)
    assert names.find("odds_api", "C. Martin", EVERYONE) is None
    # The same letters mean one player in one game and another in the next.
    assert names.find("odds_api", "T. Young", {TRAE_YOUNG, KEVIN_DURANT}) == FoundPlayer(
        TRAE_YOUNG, SHORTENED
    )
    assert names.find("odds_api", "T. Young", {THADDEUS_YOUNG}) == FoundPlayer(THADDEUS_YOUNG, SHORTENED)
    # A whole first name that only starts another is not cut short: it needs a line in the seed file.
    assert names.find("odds_api", "Mo Wagner", EVERYONE) is None
    assert names.find("odds_api", "Jal Green", EVERYONE) is None


def test_a_note_in_brackets_is_set_aside() -> None:
    names = player_names()
    assert names.find("odds_api", "Jalen (2001) Johnson", EVERYONE) == FoundPlayer(JALEN_JOHNSON, EXACT)
    assert names.find("odds_api", "Kevin Durant (HOU)", EVERYONE) == FoundPlayer(KEVIN_DURANT, EXACT)
    assert names.find("odds_api", "K. Durant (HOU)", EVERYONE) == FoundPlayer(KEVIN_DURANT, SHORTENED)


def test_the_nearest_player_has_the_same_last_name_and_is_only_a_suggestion() -> None:
    names = player_names([])
    # The reports and the books printed Bub Carrington as Carlton.
    assert names.find("odds_api", "Carlton Carrington", EVERYONE) is None
    assert names.nearest("Carlton Carrington", EVERYONE) == BUB_CARRINGTON
    assert names.nearest("Nicolas Claxton", EVERYONE) == NIC_CLAXTON
    # Of two with the last name, the one with the same first letter.
    assert names.nearest("Moe Wagner", {FRANZ_WAGNER, MORITZ_WAGNER}) == MORITZ_WAGNER
    assert names.nearest("Kenyon Martin Jr.", {KJ_MARTIN, CODY_MARTIN, CALEB_MARTIN}) == KJ_MARTIN
    # Two as near as each other, or nobody with the last name, and nothing is suggested.
    assert names.nearest("Carl Martin", {CODY_MARTIN, CALEB_MARTIN}) is None
    assert names.nearest("Nicolas Claxton", EVERYONE - {NIC_CLAXTON}) is None
    assert names.nearest("Carlton Carrington", ()) is None
    assert names.nearest("", EVERYONE) is None


def test_the_seed_file_gives_no_name_to_two_players(home: Path) -> None:
    paths = database(home)
    lines = rows(paths, "SELECT source, name, player_id FROM ref.player_names")
    assert len(lines) == 50
    assert {source for source, _, _ in lines} == {"all", "odds_api"}
    by_name: dict[str, set[int]] = {}
    for _, name, player_id in lines:
        by_name.setdefault(without_suffix(clean(name)), set()).add(player_id)
    assert [name for name, players in by_name.items() if len(players) > 1] == []
