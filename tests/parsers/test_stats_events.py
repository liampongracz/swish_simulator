"""The reader of the NBA's second play-by-play, PlayByPlayV3, on saved real files."""

import json
from collections import Counter
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import events
from swish.parsers.sources.stats_events import StatsEvent, StatsLog, plain, read_stats_events
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    ROCKETS,
    SECOND_PLAY_BY_PLAY,
    SPURS,
    SPURS_ROCKETS,
    SavedGame,
    changed,
    game_file,
)

CASTLE, SENGUN, THOMPSON, FOX, BARNES = 1642264, 1630578, 1641708, 1628368, 203084


def log_of(game: SavedGame) -> StatsLog:
    return read_stats_events(game_file(game, SECOND_PLAY_BY_PLAY))


def action(log: StatsLog, number: int) -> StatsEvent:
    return next(event for event in log.events if event.action_number == number)


def altered(game: SavedGame, change: Any) -> bytes:
    def on_actions(whole: Any) -> None:
        change(whole["game"]["actions"])

    return changed(game_file(game, SECOND_PLAY_BY_PLAY), on_actions)


def test_the_second_play_by_play_gives_one_action_a_number() -> None:
    log = log_of(SPURS_ROCKETS)

    # The file has 497 rows. The 26 steals and blocks are put on the turnover or the shot above them.
    rows = json.loads(game_file(SPURS_ROCKETS, SECOND_PLAY_BY_PLAY))["game"]["actions"]
    assert (len(rows), sum(not row["actionType"] for row in rows)) == (497, 26)
    assert (log.game_id, len(log.events), log.periods, log.unknown) == ("0022500615", 471, 4, ())
    assert len({event.action_number for event in log.events}) == 471
    assert set(Counter(event.action_type for event in log.events)) <= set(events.ACTION_TYPES)
    assert log.points_by_team() == {ROCKETS: 111, SPURS: 106}


def test_a_shot_a_rebound_and_a_free_throw() -> None:
    log = log_of(SPURS_ROCKETS)
    shot, rebound, free_throw = (action(log, number) for number in (7, 8, 28))

    assert (shot.action_type, shot.sub_type, shot.is_made, shot.shot_value) == (
        "shot",
        "step_back_jump_shot",
        False,
        3,
    )
    assert (shot.team_id, shot.player_id, shot.period, shot.clock_seconds) == (SPURS, CASTLE, 1, 700.0)
    assert (shot.x_ft, shot.y_ft, shot.shot_distance_ft) == (-10.7, 22.4, 25.0)
    assert (rebound.action_type, rebound.team_id, rebound.player_id) == ("rebound", ROCKETS, SENGUN)
    assert (free_throw.action_type, free_throw.sub_type, free_throw.is_made) == (
        "free_throw",
        "1_of_1",
        False,
    )
    assert (free_throw.points, action(log, 12).points) == (0, 2)


def test_a_steal_and_a_block_are_on_the_turnover_and_the_shot() -> None:
    log = log_of(SPURS_ROCKETS)
    turnover, layup = action(log, 54), action(log, 47)

    assert (turnover.player_id, turnover.steal_player_id, turnover.block_player_id) == (
        THOMPSON,
        BARNES,
        None,
    )
    assert (layup.player_id, layup.block_player_id, layup.is_made) == (FOX, THOMPSON, False)


def test_the_player_who_assisted_is_read_from_the_description() -> None:
    dunk = action(log_of(SPURS_ROCKETS), 12)

    assert dunk.description == "Thompson 3' Cutting Dunk Shot (2 PTS) (Sengun 1 AST)"
    assert (dunk.assist_name, dunk.assist_player_id) == ("Sengun", SENGUN)


def test_a_name_is_matched_without_its_accents() -> None:
    assert plain("Dončić") == "Doncic"
    assert plain("Schröder") == "Schroder"
    # The rows spell him Schröder, and the descriptions of the baskets he set up Schroder.
    log = log_of(CELTICS_KNICKS)
    named = [event for event in log.events if event.assist_name is not None]

    assert len(named) == 61
    assert sum(event.assist_name == "Schroder" for event in named) > 0
    assert all(event.assist_player_id is not None for event in named)


def test_a_name_two_teammates_share_names_no_one() -> None:
    def another_sengun(actions: Any) -> None:
        other = next(one for one in actions if one["personId"] == THOMPSON and one["teamId"] == ROCKETS)
        other["playerName"] = "Sengun"

    dunk = action(read_stats_events(altered(SPURS_ROCKETS, another_sengun)), 12)

    assert (dunk.assist_name, dunk.assist_player_id) == ("Sengun", None)


def test_an_action_of_a_team_has_no_player() -> None:
    log = log_of(SPURS_ROCKETS)
    rebound, heave = action(log, 45), action(log, 517)

    # The file writes the team's ID where a player's would be.
    assert (rebound.team_id, rebound.player_id, rebound.description) == (SPURS, None, "Spurs Rebound")
    assert (heave.action_type, heave.team_id, heave.player_id, heave.is_made) == ("heave", None, None, None)


def test_overtime_is_counted() -> None:
    log = log_of(CELTICS_KNICKS)

    assert log.periods == 6
    assert log.points_by_team() == {CELTICS_KNICKS.home: 138, CELTICS_KNICKS.away: 134}


def test_an_action_type_the_reader_does_not_know_is_kept_and_reported() -> None:
    def rename(actions: Any) -> None:
        actions[3]["actionType"] = "Drone Delay"

    log = read_stats_events(altered(SPURS_ROCKETS, rename))

    assert log.unknown == ("Drone Delay",)
    assert sum(event.action_type == "drone_delay" for event in log.events) == 1


def test_a_second_play_by_play_that_is_not_one_is_turned_down() -> None:
    with pytest.raises(ParserError, match="not valid JSON"):
        read_stats_events(b"<html>")
    with pytest.raises(ParserError, match='no "game" part'):
        read_stats_events(b'{"message": "nothing"}')
    with pytest.raises(ParserError, match="doesn't say which game"):
        read_stats_events(json.dumps({"game": {"actions": []}}).encode())
    with pytest.raises(ParserError, match="lists no actions"):
        read_stats_events(json.dumps({"game": {"gameId": "0022500615", "actions": []}}).encode())

    def no_clock(actions: Any) -> None:
        actions[5]["clock"] = "11:40"

    with pytest.raises(ParserError, match="isn't laid out as expected"):
        read_stats_events(altered(SPURS_ROCKETS, no_clock))

    def twice(actions: Any) -> None:
        shots = [one for one in actions if one["actionType"] == "Missed Shot"]
        shots[1]["actionNumber"] = shots[0]["actionNumber"]

    with pytest.raises(ParserError, match="more than once"):
        read_stats_events(altered(SPURS_ROCKETS, twice))
