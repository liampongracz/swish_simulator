"""The event reader: one row for each action of the live play-by-play, on saved real files."""

import json
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import events
from swish.parsers.sources.box_scores import read_box_score
from swish.parsers.sources.events import Event, EventLog, read_events, shot_zone
from tests.parsers.helpers import (
    CELTICS_BUCKS,
    CELTICS_KNICKS,
    LIVE,
    MAVERICKS_HEAT,
    NUGGETS_WOLVES,
    PLAY_BY_PLAY,
    ROCKETS,
    SPURS,
    SPURS_ROCKETS,
    SavedGame,
    changed,
    game_file,
)

CASTLE, SENGUN, THOMPSON, FOX, WEMBANYAMA, OKOGIE, BARNES = (
    1642264,
    1630578,
    1641708,
    1628368,
    1641705,
    1629006,
    203084,
)


def log_of(game: SavedGame) -> EventLog:
    return read_events(game_file(game, PLAY_BY_PLAY, LIVE))


def action(log: EventLog, number: int) -> Event:
    return next(event for event in log.events if event.action_number == number)


def altered(game: SavedGame, change: Any) -> bytes:
    """A game's play-by-play with its list of actions changed."""

    def on_actions(whole: Any) -> None:
        change(whole["game"]["actions"])

    return changed(game_file(game, PLAY_BY_PLAY, LIVE), on_actions)


def test_a_play_by_play_gives_every_action_in_order_of_play() -> None:
    log = log_of(SPURS_ROCKETS)

    assert (log.game_id, log.periods, log.team_ids) == ("0022500615", 4, (ROCKETS, SPURS))
    assert len(log.events) == 576
    assert (log.unknown, log.unknown_fouls) == ((), ())
    assert [event.order_number for event in log.events] == sorted(event.order_number for event in log.events)
    assert Counter(event.action_type for event in log.events) == {
        "substitution": 142,
        "shot": 188,
        "rebound": 112,
        "free_throw": 32,
        "foul": 28,
        "turnover": 23,
        "block": 14,
        "steal": 12,
        "timeout": 12,
        "period": 8,
        "jump_ball": 2,
        "violation": 1,
        "heave": 1,
        "game": 1,
    }
    assert set(Counter(event.action_type for event in log.events)) <= set(events.ACTION_TYPES)


def test_actions_out_of_order_in_the_file_are_put_in_order() -> None:
    backward = read_events(altered(SPURS_ROCKETS, lambda actions: actions.reverse()))

    assert backward == log_of(SPURS_ROCKETS)


def test_a_missed_three_has_its_time_its_place_and_its_zone() -> None:
    shot = action(log_of(SPURS_ROCKETS), 7)

    assert (shot.period, shot.clock_seconds, shot.elapsed_seconds) == (1, 700.0, 20.0)
    assert shot.wall_clock_at == datetime(2026, 1, 21, 1, 35, 27, 900000, tzinfo=UTC)
    assert (shot.team_id, shot.player_id) == (SPURS, CASTLE)
    assert (shot.action_type, shot.sub_type, shot.shot_value, shot.is_made) == ("shot", "jump_shot", 3, False)
    # Feet from the basket: across the court, and out toward midcourt.
    assert (shot.x_ft, shot.y_ft, shot.shot_distance_ft) == (-10.7, 22.4, 24.78)
    assert (shot.area, shot_zone(shot)) == ("Above the Break 3", "above_break_three")
    assert (shot.home_score, shot.away_score, shot.points) == (0, 0, 0)
    assert shot.description == "MISS S. Castle 24' step back 3PT"
    # What has no column stays, under the feed's own name for it.
    assert shot.extra == {
        "descriptor": "step back",
        "x": 29.39,
        "y": 71.32,
        "area_detail": "24+ Left Center",
        "side": "left",
        "possession": SPURS,
        "edited": "2026-01-21T01:35:33Z",
    }


def test_a_made_shot_names_who_assisted_and_a_missed_one_who_blocked_it() -> None:
    log = log_of(SPURS_ROCKETS)
    dunk, layup = action(log, 12), action(log, 47)

    assert (dunk.player_id, dunk.assist_player_id, dunk.sub_type) == (THOMPSON, SENGUN, "dunk")
    assert (dunk.is_made, dunk.points, dunk.home_score, dunk.away_score) == (True, 2, 2, 0)
    assert dunk.has("pointsinthepaint")
    assert shot_zone(dunk) == "restricted_area"
    assert (layup.player_id, layup.block_player_id, layup.is_made) == (FOX, THOMPSON, False)
    assert shot_zone(layup) == "paint"


def test_a_foul_names_who_drew_it_and_the_official_who_called_it() -> None:
    foul = action(log_of(SPURS_ROCKETS), 26)

    assert (foul.action_type, foul.sub_type) == ("foul", "shooting")
    assert (foul.player_id, foul.foul_drawn_player_id, foul.official_id) == (WEMBANYAMA, OKOGIE, 202058)
    assert (foul.x_ft, foul.y_ft) == (None, None)
    # The feed's own two words for the foul stay beside the one code they become.
    assert (foul.extra["sub_type"], foul.extra["descriptor"]) == ("personal", "shooting")


def test_every_kind_of_foul_in_the_saved_games_has_a_code() -> None:
    for game in (SPURS_ROCKETS, CELTICS_KNICKS, MAVERICKS_HEAT, CELTICS_BUCKS, NUGGETS_WOLVES):
        log = log_of(game)
        fouls = {event.sub_type for event in log.events if event.action_type == "foul"}
        assert fouls <= set(events.FOUL_TYPES)
        assert log.unknown_fouls == ()
    assert {"personal", "shooting", "loose_ball", "offensive", "charge"} <= events.PERSONAL_FOULS
    assert not events.PERSONAL_FOULS & events.TECHNICAL_FOULS


def test_a_foul_and_an_action_the_parser_does_not_know_are_kept_and_reported() -> None:
    def rename(actions: Any) -> None:
        foul = next(one for one in actions if one["actionNumber"] == 26)
        foul["descriptor"] = "hip check"
        actions[3]["actionType"] = "drone"

    log = read_events(altered(SPURS_ROCKETS, rename))

    assert (log.unknown, log.unknown_fouls) == (("drone",), ("personal hip check",))
    assert action(log, 26).sub_type == "personal_hip_check"
    assert sum(event.action_type == "drone" for event in log.events) == 1


def test_a_rebound_a_turnover_a_steal_and_a_free_throw() -> None:
    log = log_of(SPURS_ROCKETS)
    rebound, turnover, steal, free_throw = (action(log, number) for number in (8, 54, 55, 28))

    assert (rebound.sub_type, rebound.player_id, rebound.team_id) == ("defensive", SENGUN, ROCKETS)
    assert rebound.extra["shot_action_number"] == 7
    assert (turnover.player_id, turnover.steal_player_id) == (THOMPSON, BARNES)
    assert (steal.action_type, steal.player_id, steal.team_id) == ("steal", BARNES, SPURS)
    assert (free_throw.sub_type, free_throw.player_id, free_throw.is_made) == ("1_of_1", OKOGIE, False)


def test_a_heave_is_the_teams_and_has_no_player_no_place_and_no_result() -> None:
    heave = action(log_of(SPURS_ROCKETS), 517)

    assert (heave.action_type, heave.team_id, heave.player_id, heave.is_team) == ("heave", SPURS, None, True)
    assert (heave.x_ft, heave.y_ft, heave.area, heave.is_made) == (None, None, None, None)
    assert (heave.shot_value, heave.shot_distance_ft, heave.points) == (3, 82.42, 0)
    assert "area_detail" not in heave.extra
    assert shot_zone(heave) is None


def test_overtime_periods_are_five_minutes() -> None:
    log = log_of(CELTICS_KNICKS)

    assert log.periods == 6
    starts = [
        event.elapsed_seconds
        for event in log.events
        if (event.action_type, event.sub_type) == ("period", "start")
    ]
    assert starts == [0.0, 720.0, 1440.0, 2160.0, 2880.0, 3180.0]
    assert log.events[-1].elapsed_seconds == 3480.0
    assert [events.period_seconds(period) for period in (1, 4, 5, 6)] == [720, 720, 300, 300]


def test_the_clock_and_the_codes() -> None:
    assert events.clock_seconds("PT11M40.00S") == 700.0
    assert events.clock_seconds("PT00M00.30S") == 0.3
    assert events.clock_seconds("11:40") is None
    assert events.clock_seconds(None) is None
    assert events.code("Jump Shot") == "jump_shot"
    assert events.code("3-second-violation") == "3_second_violation"
    assert events.code("jumpBall") == "jump_ball"
    assert events.code("") is None


@pytest.mark.parametrize(
    "game", [SPURS_ROCKETS, CELTICS_KNICKS, MAVERICKS_HEAT, CELTICS_BUCKS, NUGGETS_WOLVES]
)
def test_the_running_score_follows_the_actions(game: SavedGame) -> None:
    log = log_of(game)

    assert log.score_problems(game.home, game.away) == []
    assert log.final_score == (game.home_score, game.away_score)


def test_a_running_score_that_does_not_follow_says_where() -> None:
    def lose_a_basket(actions: Any) -> None:
        dunk = next(one for one in actions if one["actionNumber"] == 12)
        dunk["shotResult"] = "Missed"

    log = read_events(altered(SPURS_ROCKETS, lose_a_basket))

    # One break is reported once: the count goes on from the feed's score.
    assert log.score_problems(ROCKETS, SPURS) == [
        "after action 12 the feed has 2 to 0, home team first, and the actions add up to 0 to 0"
    ]


def test_a_basket_for_a_team_that_is_not_in_the_game_is_a_problem() -> None:
    assert log_of(SPURS_ROCKETS).score_problems(ROCKETS, 1610612738)[0] == (
        f"action 14 scores for team {SPURS}, which isn't in the game"
    )


@pytest.mark.parametrize("game", [SPURS_ROCKETS, CELTICS_KNICKS, MAVERICKS_HEAT])
def test_the_actions_add_up_to_the_box_score(game: SavedGame) -> None:
    box = read_box_score(game_file(game, "boxscoretraditionalv3"))
    tally = log_of(game).tally()

    for player in box.players:
        if player.played:
            assert tally.players.get(player.player_id, dict.fromkeys(events.COUNTS, 0)) == player.counts
    assert {player_id for player_id, line in tally.players.items() if any(line.values())} <= {
        player.player_id for player in box.players if player.played
    }
    for team in box.teams:
        assert tally.teams[team.team_id] == team.counts
    assert set(tally.team_of.values()) == {game.home, game.away}


def test_rebounds_and_turnovers_of_a_team_are_counted_apart() -> None:
    tally = log_of(CELTICS_KNICKS).tally()

    assert tally.team_rebounds == {1610612752: 11, 1610612738: 6}
    assert tally.team_turnovers == {1610612752: 2}


def test_a_blocked_heave_is_a_block_and_no_ones_shot() -> None:
    log = log_of(SPURS_ROCKETS)
    blocked = [
        replace(event, block_player_id=THOMPSON) if event.action_type == "heave" else event
        for event in log.events
    ]

    before, after = log.tally(), replace(log, events=tuple(blocked)).tally()

    assert after.players[THOMPSON]["blk"] == before.players[THOMPSON]["blk"] + 1
    assert after.teams[SPURS] == before.teams[SPURS]


def test_the_five_zones() -> None:
    log = log_of(SPURS_ROCKETS)
    shots = [event for event in log.events if event.action_type == "shot"]

    assert Counter(shot_zone(shot) for shot in shots) == {
        "above_break_three": 58,
        "paint": 47,
        "restricted_area": 39,
        "midrange": 25,
        "corner_three": 19,
    }
    # The feed's own label is coarser at the edges of the paint and the restricted area.
    assert log.zone_disagreements() == 6
    assert set(events.ZONE_LABELS.values()) == set(events.SHOT_ZONES)

    def at(x: float, y: float, value: int = 2) -> str | None:
        return shot_zone(replace(shots[0], x_ft=x, y_ft=y, shot_value=value))

    assert at(0.0, 4.0) == "restricted_area"
    assert at(0.0, 4.1) == "paint"
    assert at(8.0, 13.75) == "paint"
    assert at(8.1, 5.0) == "midrange"
    assert at(0.0, 13.8) == "midrange"
    assert at(22.0, 9.25, 3) == "corner_three"
    assert at(22.0, 9.3, 3) == "above_break_three"
    assert shot_zone(replace(shots[0], x_ft=None, y_ft=None)) is None


def test_a_shot_with_no_legacy_spot_is_placed_from_its_share_of_the_court() -> None:
    whole = log_of(MAVERICKS_HEAT)

    def no_legacy(actions: Any) -> None:
        for one in actions:
            one.pop("xLegacy", None)
            one.pop("yLegacy", None)

    placed = read_events(altered(MAVERICKS_HEAT, no_legacy))

    shots = [event for event in whole.events if event.action_type == "shot"]
    assert len(shots) == 186
    for shot in shots:
        other = action(placed, shot.action_number)
        assert shot.x_ft is not None and shot.y_ft is not None
        assert other.x_ft is not None and other.y_ft is not None
        assert abs(other.x_ft - shot.x_ft) <= 1 and abs(other.y_ft - shot.y_ft) <= 1


def test_a_shot_with_no_spot_at_all_has_no_zone() -> None:
    def nowhere(actions: Any) -> None:
        shot = next(one for one in actions if one["actionNumber"] == 7)
        for name in ("xLegacy", "yLegacy", "x", "y"):
            shot[name] = None

    shot = action(read_events(altered(SPURS_ROCKETS, nowhere)), 7)

    assert (shot.x_ft, shot.y_ft, shot_zone(shot)) == (None, None, None)


def test_a_play_by_play_that_is_not_one_is_turned_down() -> None:
    with pytest.raises(ParserError, match="not valid JSON"):
        read_events(b"<html>")
    with pytest.raises(ParserError, match='no "game" part'):
        read_events(b'{"message": "nothing"}')
    with pytest.raises(ParserError, match="doesn't say which game"):
        read_events(json.dumps({"game": {"actions": []}}).encode())
    with pytest.raises(ParserError, match="lists no actions"):
        read_events(json.dumps({"game": {"gameId": "0022500615", "actions": []}}).encode())

    def no_clock(actions: Any) -> None:
        actions[5]["clock"] = "11:40"

    with pytest.raises(ParserError, match="isn't laid out as expected"):
        read_events(altered(SPURS_ROCKETS, no_clock))

    def twice(actions: Any) -> None:
        actions[5]["actionNumber"] = actions[6]["actionNumber"]

    with pytest.raises(ParserError, match="more than once"):
        read_events(altered(SPURS_ROCKETS, twice))
