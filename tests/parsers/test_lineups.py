"""The lineups parser's reader: what one copy of the daily lineups file says of each team."""

import json
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import lineups
from swish.parsers.sources.lineups import CONFIRMED, EXPECTED, Listed, TeamLineup
from tests.parsers.helpers import (
    LINEUPS_ACTIVE_LIST,
    LINEUPS_CONFIRMED,
    LINEUPS_EVENING,
    LINEUPS_FIRST_TIP,
    LINEUPS_MORNING,
    lineups_copy,
)

PISTONS, MAGIC, CELTICS, WIZARDS = 1610612765, 1610612753, 1610612738, 1610612764
PISTONS_MAGIC, CELTICS_WIZARDS, MAVERICKS_NUGGETS = "0022600052", "0022600053", "0022600054"
PISTONS_FIVE = {1628381, 1628989, 1630595, 1641709, 1642450}


def team(stamp: str, game_id: str, team_id: int) -> TeamLineup:
    games = {game.game_id: game for game in lineups.read_lineups(lineups_copy(stamp))}
    [found] = [one for one in games[game_id].teams if one.team_id == team_id]
    return found


def starters(entry: TeamLineup) -> set[int]:
    return {player.player_id for player in entry.players if player.is_starter}


def test_a_morning_copy_has_each_teams_expected_five_and_says_nothing_of_who_is_active() -> None:
    games = lineups.read_lineups(lineups_copy(LINEUPS_MORNING))
    assert [game.game_id for game in games] == [PISTONS_MAGIC, CELTICS_WIZARDS, MAVERICKS_NUGGETS]
    for game in games:
        # The away team first.
        assert len(game.teams) == 2
        for entry in game.teams:
            assert entry.lineup_type == EXPECTED
            assert not entry.has_active_list
            assert [(player.is_starter, player.is_active) for player in entry.players] == [(True, None)] * 5
    assert [entry.team_id for entry in games[0].teams] == [PISTONS, MAGIC]
    assert starters(games[0].teams[0]) == PISTONS_FIVE


def test_the_active_list_comes_while_the_five_is_still_expected() -> None:
    pistons = team(LINEUPS_ACTIVE_LIST, PISTONS_MAGIC, PISTONS)
    assert pistons.lineup_type == EXPECTED
    assert pistons.has_active_list
    # The file lists the five twice here, once as starters and once on the active list: 23 rows, 18 players.
    assert len(pistons.players) == 18
    assert starters(pistons) == PISTONS_FIVE
    assert sum(player.is_active is True for player in pistons.players) == 13
    assert sum(player.is_active is False for player in pistons.players) == 5
    assert all(player.is_active for player in pistons.players if player.is_starter)
    # The players are in the order of their IDs.
    assert list(pistons.players) == sorted(pistons.players)
    # The later games are as they were in the morning.
    assert team(LINEUPS_ACTIVE_LIST, CELTICS_WIZARDS, CELTICS) == team(
        LINEUPS_MORNING, CELTICS_WIZARDS, CELTICS
    )


def test_the_five_is_confirmed_later_with_the_active_list() -> None:
    pistons = team(LINEUPS_CONFIRMED, PISTONS_MAGIC, PISTONS)
    assert pistons.lineup_type == CONFIRMED
    assert pistons.has_active_list
    assert starters(pistons) == PISTONS_FIVE
    assert len(pistons.players) == 18
    # One player went from active to inactive in the half hour between the two copies.
    assert sum(player.is_active is False for player in pistons.players) == 6


def test_a_confirmed_five_can_change_at_the_tip() -> None:
    pistons = team(LINEUPS_FIRST_TIP, PISTONS_MAGIC, PISTONS)
    assert pistons.lineup_type == CONFIRMED
    assert starters(pistons) == PISTONS_FIVE - {1630595} | {1630198}


def test_an_evening_copy_has_every_team_confirmed() -> None:
    games = lineups.read_lineups(lineups_copy(LINEUPS_EVENING))
    assert len(games) == 5
    for game in games:
        for entry in game.teams:
            assert entry.lineup_type == CONFIRMED and entry.has_active_list
            assert len(starters(entry)) == 5
            assert all(player.is_active is not None for player in entry.players)


def row(
    player_id: int, lineup: str = "Expected", roster: str = "Active", position: str = "PG"
) -> dict[str, Any]:
    return {
        "personId": player_id,
        "playerName": f"Player {player_id}",
        "lineupStatus": lineup,
        "rosterStatus": roster,
        "position": position,
    }


def listed(player_id: int, roster: str = "Active") -> dict[str, Any]:
    return row(player_id, "Confirmed", roster, "")


def a_file(away: list[dict[str, Any]], home: list[dict[str, Any]] | None = None) -> bytes:
    game = {
        "gameId": "0022600001",
        "awayTeam": {"teamId": 1, "teamAbbreviation": "AAA", "players": away},
        "homeTeam": {"teamId": 2, "teamAbbreviation": "HHH", "players": home or []},
    }
    return json.dumps({"games": [game]}).encode()


def read_away(away: list[dict[str, Any]]) -> TeamLineup:
    [game] = lineups.read_lineups(a_file(away))
    [entry] = game.teams
    return entry


def test_a_team_with_no_player_listed_is_left_out() -> None:
    [game] = lineups.read_lineups(a_file([row(1)]))
    assert [entry.team_id for entry in game.teams] == [1]
    [empty] = lineups.read_lineups(a_file([]))
    assert empty.teams == ()


def test_an_expected_starter_is_only_as_active_as_the_list_says() -> None:
    entry = read_away([row(1), row(2), listed(1), listed(2, "Inactive"), listed(3)])
    assert entry.lineup_type == EXPECTED
    assert entry.players == (Listed(1, True, True), Listed(2, True, False), Listed(3, False, True))


def test_a_confirmed_starter_is_active_even_with_no_list() -> None:
    entry = read_away([row(1, "Confirmed"), row(2, "Confirmed")])
    assert entry.lineup_type == CONFIRMED and not entry.has_active_list
    assert entry.players == (Listed(1, True, True), Listed(2, True, True))


def test_an_active_list_with_no_five_says_nothing_of_who_starts() -> None:
    entry = read_away([listed(1), listed(2, "Inactive")])
    assert entry.lineup_type == CONFIRMED and entry.has_active_list
    assert entry.players == (Listed(1, None, True), Listed(2, None, False))


@pytest.mark.parametrize(
    ("away", "home", "message"),
    [
        ([row(1, lineup="Probable")], None, "has the lineup status 'Probable'"),
        ([row(1, roster="Suspended")], None, "the roster status 'Suspended'"),
        ([row(1), row(1)], None, "Player 1 is listed as a starter twice"),
        ([row(1), listed(2), listed(2)], None, "Player 2 is on the active list twice"),
        ([row(1, "Expected", "Active", "")], None, "Player 1 is marked Expected and has no position"),
        ([row(1, "Confirmed", "Inactive")], None, "Player 1 is a starter whose own row says Inactive"),
        ([row(number) for number in range(6)], None, r"6 players have a position\. A team starts 5\."),
        ([row(1), row(2, "Confirmed")], None, "some starters are marked Expected and some Confirmed"),
        ([row(1)], [row(1)], "lists player 1 under both teams"),
        ([{"playerName": "Nobody"}], None, "a player has no ID"),
    ],
)
def test_a_file_the_reader_cant_trust_is_not_read(
    away: list[dict[str, Any]], home: list[dict[str, Any]] | None, message: str
) -> None:
    with pytest.raises(ParserError, match=message) as error:
        lineups.read_lineups(a_file(away, home))
    assert "game 0022600001" in str(error.value).lower()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"<html>", "The file isn't JSON"),
        (b"[]", "The file has no list of games"),
        (b'{"games": {}}', "The file has no list of games"),
        (b'{"games": [{"gameId": ""}]}', "A game has no ID"),
        (
            json.dumps({"games": json.loads(a_file([row(1)]))["games"] * 2}).encode(),
            "Game 0022600001 is in the file twice",
        ),
        (b'{"games": [{"gameId": "0022600001", "homeTeam": {"teamId": 2, "players": []}}]}', "no awayTeam"),
        (
            b'{"games": [{"gameId": "0022600001", "awayTeam": {"teamId": 2, "players": 7}, '
            b'"homeTeam": {"teamId": 3, "players": []}}]}',
            "the players aren't a list",
        ),
        (
            json.dumps(
                {
                    "games": [
                        {
                            "gameId": "0022600001",
                            "awayTeam": {"teamId": 2, "players": [row(1)]},
                            "homeTeam": {"teamId": 2, "players": [row(2)]},
                        }
                    ]
                }
            ).encode(),
            "lists team 2 on both sides",
        ),
    ],
)
def test_a_file_of_the_wrong_shape_is_not_read(content: bytes, message: str) -> None:
    with pytest.raises(ParserError, match=message):
        lineups.read_lineups(content)
