"""The reference parser's readers: what each of the six reference files says about players."""

from datetime import date
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import reference
from swish.parsers.sources.reference import Pick, PlayerFacts, birth_date, height_inches, position
from tests.parsers.helpers import changed, raw

INDEX = "nba_stats/playerindex_some_players"
DRAFT = "nba_stats/drafthistory_some_picks"
COMBINE = "nba_stats/draftcombinestats_2024-25"
ROSTER = "nba_stats/commonteamroster_1610612747_2024-25"
DETAILS = "nba_stats/commonplayerinfo_1629029"
TOTALS = "nba_stats/leaguedashplayerstats_2026-27_some_players"

LUKA, LEBRON, SABONIS, BRADLEY, BECKER, ZELLER = 1629029, 2544, 717, 76233, 76137, 202545


def test_heights_birth_dates_and_positions_are_read_however_a_file_writes_them() -> None:
    assert height_inches("6-10") == 82 and height_inches("7-0") == 84
    assert height_inches("") is None and height_inches(None) is None and height_inches("6'10") is None

    assert birth_date("MAR 03, 1998") == date(1998, 3, 3)
    # Every month, and October above all: its name has a T in it, as a time does.
    assert birth_date("OCT 06, 2004") == date(2004, 10, 6)
    assert birth_date("Dec 30, 1984") == date(1984, 12, 30)
    assert birth_date("1999-02-28T00:00:00") == date(1999, 2, 28)
    assert birth_date("") is None and birth_date(None) is None and birth_date("FEB 30, 1999") is None

    assert position("G-F") == "G-F" and position("Forward-Guard") == "F-G" and position("Center") == "C"
    assert position("") is None and position(None) is None


def test_the_player_index_gives_each_players_size_position_draft_slot_and_first_season() -> None:
    players = {facts.player_id: facts for facts in reference.read_player_index(raw(INDEX))}
    assert len(players) == 29
    assert players[LUKA] == PlayerFacts(
        player_id=LUKA,
        full_name="Luka Dončić",
        height_in=80,
        weight_lb=230,
        position="F-G",
        draft_year=2018,
        draft_round=1,
        draft_pick=3,
        first_season=2018,
    )
    # An undrafted player, and one from 1946 the index has only a name and a year for.
    assert (players[ZELLER].draft_year, players[ZELLER].draft_round, players[ZELLER].draft_pick) == (
        None,
    ) * 3
    assert players[BECKER] == PlayerFacts(player_id=BECKER, full_name="Moe Becker", first_season=1946)
    assert all(facts.birth_date is None for facts in players.values())


def test_the_draft_history_gives_every_pick_with_no_overall_number_for_the_oldest_drafts() -> None:
    picks = reference.read_draft_history(raw(DRAFT))
    assert len(picks) == 22
    assert Pick(LEBRON, 2003, 1, 1) in picks
    # Drafted twice, and both picks are listed.
    assert [pick for pick in picks if pick.player_id == SABONIS] == [
        Pick(SABONIS, 1986, 1, 24),
        Pick(SABONIS, 1985, 4, 77),
    ]
    # A territorial pick of 1965: the NBA has 0 for its round and its number.
    assert [pick for pick in picks if pick.player_id == BRADLEY] == [Pick(BRADLEY, 1965, None, None)]


def test_a_combine_gives_its_year_and_each_measured_wingspan() -> None:
    year, spans = reference.read_combine(raw(COMBINE))
    assert year == 2024
    assert spans[1642369] == 84.75 and spans[1642355] == 79.25

    def unmeasured(whole: Any) -> None:
        table = whole["resultSets"][0]
        table["rowSet"][0][table["headers"].index("WINGSPAN")] = None

    assert len(reference.read_combine(changed(raw(COMBINE), unmeasured))[1]) == len(spans) - 1

    # The combines of the early 2000s list prospects the NBA never gave an ID, as -1. Such a row is
    # left out and the rest of the file is read. Any other ID that isn't one still fails the file.
    def without_an_id(whole: Any) -> None:
        table = whole["resultSets"][0]
        table["rowSet"][0][table["headers"].index("PLAYER_ID")] = -1

    def with_a_bad_id(whole: Any) -> None:
        table = whole["resultSets"][0]
        table["rowSet"][0][table["headers"].index("PLAYER_ID")] = 0

    assert len(reference.read_combine(changed(raw(COMBINE), without_an_id))[1]) == len(spans) - 1
    with pytest.raises(ParserError, match="has a row with 0 as its player"):
        reference.read_combine(changed(raw(COMBINE), with_a_bad_id))


def test_a_roster_gives_each_players_birth_date() -> None:
    players = {facts.player_id: facts for facts in reference.read_roster(raw(ROSTER))}
    assert len(players) == 17
    assert players[LEBRON] == PlayerFacts(
        player_id=LEBRON,
        full_name="LeBron James",
        birth_date=date(1984, 12, 30),
        height_in=81,
        weight_lb=250,
        position="F",
    )
    assert all(facts.birth_date is not None for facts in players.values())

    # Between seasons a team's roster can come back with nobody on it. Only the request says whose it is.
    empty = changed(raw(ROSTER), lambda whole: whole["resultSets"][0]["rowSet"].clear())
    assert reference.read_roster(empty) == []
    assert reference.read_roster_list(empty) == (1610612747, [])
    with pytest.raises(ParserError, match="names 0 teams"):
        reference.read_roster_list(changed(empty, lambda whole: whole["parameters"].pop("TeamID")))


def test_a_players_details_give_his_birth_date_and_the_rest() -> None:
    assert reference.read_player_details(raw(DETAILS)) == PlayerFacts(
        player_id=LUKA,
        full_name="Luka Dončić",
        birth_date=date(1999, 2, 28),
        height_in=80,
        weight_lb=230,
        position="F-G",
        draft_year=2018,
        draft_round=1,
        draft_pick=3,
        first_season=2018,
    )

    def undrafted(whole: Any) -> None:
        table = whole["resultSets"][0]
        for column in ("DRAFT_YEAR", "DRAFT_ROUND", "DRAFT_NUMBER"):
            table["rowSet"][0][table["headers"].index(column)] = "Undrafted"

    facts = reference.read_player_details(changed(raw(DETAILS), undrafted))
    assert (facts.draft_year, facts.draft_round, facts.draft_pick) == (None, None, None)


def test_season_totals_give_one_line_for_each_player_under_the_usual_short_names() -> None:
    season, lines = reference.read_season_totals(raw(TOTALS))
    assert season == 2026 and len(lines) == 10
    [luka] = [line for line in lines if line.player_id == LUKA]
    assert (luka.age, luka.games, round(luka.minutes, 1)) == (27.0, 19, 690.7)
    assert luka.totals == {
        "fgm": 220,
        "fga": 484,
        "fg3m": 86,
        "fg3a": 247,
        "ftm": 155,
        "fta": 178,
        "oreb": 8,
        "dreb": 112,
        "ast": 146,
        "tov": 93,
        "stl": 34,
        "blk": 11,
        "pf": 59,
        "pfd": 149,
        "pts": 681,
        "plus_minus": 184,
    }


def test_a_file_that_is_not_what_it_should_be_is_refused() -> None:
    with pytest.raises(ParserError, match="has no PlayerIndex table"):
        reference.read_player_index(b"<html>Access denied</html>")
    with pytest.raises(ParserError, match="has no PlayerIndex table"):
        reference.read_player_index(raw(DRAFT))

    def no_column(whole: Any) -> None:
        whole["resultSets"][0]["headers"][0] = "SOMETHING_ELSE"

    with pytest.raises(ParserError, match="has no column named PERSON_ID"):
        reference.read_player_index(changed(raw(INDEX), no_column))
    with pytest.raises(ParserError, match="a row that doesn't fit its"):
        reference.read_roster(changed(raw(ROSTER), lambda whole: whole["resultSets"][0]["rowSet"][0].pop()))
    with pytest.raises(ParserError, match="lists no players"):
        reference.read_player_index(
            changed(raw(INDEX), lambda whole: whole["resultSets"][0]["rowSet"].clear())
        )
    with pytest.raises(ParserError, match="describes 0 players"):
        reference.read_player_details(
            changed(raw(DETAILS), lambda whole: whole["resultSets"][0]["rowSet"].clear())
        )

    # Per-game averages, or the playoffs, are not a season's totals.
    with pytest.raises(ParserError, match="should hold totals for the regular season"):
        reference.read_season_totals(
            changed(raw(TOTALS), lambda whole: whole["parameters"].update(PerMode="PerGame"))
        )
    with pytest.raises(ParserError, match="should hold totals for the regular season"):
        reference.read_season_totals(
            changed(raw(TOTALS), lambda whole: whole["parameters"].update(SeasonType="Playoffs"))
        )

    def doubled(whole: Any) -> None:
        rows = whole["resultSets"][0]["rowSet"]
        rows.append(rows[0])

    with pytest.raises(ParserError, match="bad or doubled row"):
        reference.read_season_totals(changed(raw(TOTALS), doubled))
