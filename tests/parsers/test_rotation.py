"""The rotation reader: each player's spells on the floor, on saved real files."""

import json
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources.box_scores import read_box_score
from swish.parsers.sources.rotation import Rotation, Spell, read_rotation
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    ROCKETS,
    SPURS,
    SPURS_ROCKETS,
    SUNS,
    SUNS_THUNDER,
    THUNDER,
    WARRIORS_HORNETS,
    SavedGame,
    changed,
    game_file,
)

BARNES = 203084


def rotation(game: SavedGame) -> Rotation:
    return read_rotation(game_file(game, "gamerotation"))


def test_a_rotation_gives_each_spell_in_seconds_from_the_tip() -> None:
    found = rotation(SPURS_ROCKETS)

    assert (found.game_id, found.away_team_id, found.home_team_id) == ("0022500615", SPURS, ROCKETS)
    # The file counts tenths of a second: 4140.0 is 6:54 into the game.
    assert found.spells[0] == Spell(BARNES, SPURS, 0.0, 414.0, points=3, point_diff=1)
    assert found.spells[0].seconds == 414.0
    assert len(found.spells) == 79
    assert len(found.of(SPURS)) + len(found.of(ROCKETS)) == 79


def test_a_spell_with_no_length_is_left_out() -> None:
    whole = json.loads(game_file(SPURS_ROCKETS, "gamerotation"))
    listed = [row for table in whole["resultSets"] for row in table["rowSet"]]
    in_time, out_time = (
        whole["resultSets"][0]["headers"].index(name) for name in ("IN_TIME_REAL", "OUT_TIME_REAL")
    )

    assert len(listed) == 81
    assert sum(row[in_time] == row[out_time] for row in listed) == 2
    assert all(spell.seconds > 0 for spell in rotation(SPURS_ROCKETS).spells)


@pytest.mark.parametrize("game", [SPURS_ROCKETS, CELTICS_KNICKS])
def test_a_good_rotation_has_five_a_side_and_adds_up_to_the_box_score(game: SavedGame) -> None:
    found = rotation(game)
    box = read_box_score(game_file(game, "boxscoretraditionalv3"))

    assert box.game_seconds is not None
    assert found.problems(box.game_seconds) == []
    assert found.points_by_team() == {team.team_id: team.counts["points"] for team in box.teams}
    on_floor = found.seconds_by_player()
    for player in box.players:
        if player.played:
            assert player.seconds is not None
            assert abs(on_floor[player.player_id] - player.seconds) <= 1
    assert set(on_floor) == {player.player_id for player in box.players if player.played}


def test_a_rotation_whose_times_are_broken_says_where() -> None:
    assert rotation(WARRIORS_HORNETS).problems(2880) == [
        "the away team doesn't have five players on the floor for 2,168.6 seconds",
        "the away team has a spell that ends before it starts",
        "the home team doesn't have five players on the floor for 2,880.0 seconds",
        "the home team has a spell that ends before it starts",
    ]


def test_a_rotation_that_stops_short_of_the_final_horn_does_not_fit() -> None:
    # A regulation game's rotation against a game that went to overtime.
    assert rotation(SPURS_ROCKETS).problems(2880 + 300) == [
        "the away team doesn't have five players on the floor for 300.0 seconds",
        "the home team doesn't have five players on the floor for 300.0 seconds",
    ]


def test_a_player_in_two_spells_at_once_is_a_problem() -> None:
    found = rotation(SPURS_ROCKETS)
    first = found.spells[0]
    twice = Rotation(
        found.game_id,
        found.away_team_id,
        found.home_team_id,
        (*found.spells, Spell(first.player_id, first.team_id, 100.0, 200.0, 0, 0)),
    )

    assert twice.problems(2880) == [
        "the away team doesn't have five players on the floor for 100.0 seconds",
        f"the away team has player {BARNES} in two spells at once",
    ]


def test_the_points_of_a_rotation_are_what_its_spells_credit() -> None:
    # Phoenix scored 124 that night. The file credits its players 127.
    assert rotation(SUNS_THUNDER).points_by_team() == {SUNS: 127, THUNDER: 104}

    def blank(whole: Any) -> None:
        table = whole["resultSets"][0]
        table["rowSet"][0][table["headers"].index("PLAYER_PTS")] = None

    blanked = read_rotation(changed(game_file(SUNS_THUNDER, "gamerotation"), blank))
    assert blanked.points_by_team() == {SUNS: None, THUNDER: 104}


def test_a_rotation_that_is_not_one_is_turned_down() -> None:
    with pytest.raises(ParserError, match="not valid JSON"):
        read_rotation(b"<html>")
    with pytest.raises(ParserError, match='no "resultSets" part'):
        read_rotation(b'{"message": "nothing"}')

    def no_home(whole: Any) -> None:
        whole["resultSets"] = whole["resultSets"][:1]

    with pytest.raises(ParserError, match="no HomeTeam table"):
        read_rotation(changed(game_file(SPURS_ROCKETS, "gamerotation"), no_home))

    def no_column(whole: Any) -> None:
        whole["resultSets"][0]["headers"][7] = "IN_TIME"

    with pytest.raises(ParserError, match="AwayTeam table has no IN_TIME_REAL column"):
        read_rotation(changed(game_file(SPURS_ROCKETS, "gamerotation"), no_column))

    def empty(whole: Any) -> None:
        whole["resultSets"][1]["rowSet"] = []

    with pytest.raises(ParserError, match="HomeTeam table lists no spells"):
        read_rotation(changed(game_file(SPURS_ROCKETS, "gamerotation"), empty))

    def same_team(whole: Any) -> None:
        whole["resultSets"][1] = dict(whole["resultSets"][0], name="HomeTeam")

    with pytest.raises(ParserError, match="isn't one game between two teams"):
        read_rotation(changed(game_file(SPURS_ROCKETS, "gamerotation"), same_team))
