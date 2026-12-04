"""One game's event tables: the steps from who is on the floor to the rows, on a saved real game."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from swish.parsers import game_events
from swish.parsers.box_test import TeamLine
from swish.parsers.checks import Check
from swish.parsers.corrections import Hand, read_corrections
from swish.parsers.game_events import EventTables
from swish.parsers.sources.box_scores import BoxScore, read_box_score
from swish.parsers.sources.events import EventLog, read_events
from swish.parsers.sources.rotation import Rotation, read_rotation
from swish.parsers.sources.stats_events import StatsLog, read_stats_events
from tests.parsers.helpers import (
    LIVE,
    PLAY_BY_PLAY,
    ROCKETS,
    SECOND_PLAY_BY_PLAY,
    SPURS,
    SPURS_ROCKETS,
    changed,
    correction,
    game_file,
)

Change = Callable[[list[dict[str, Any]]], None]
# A Rocket who sat the game out.
ON_THE_BENCH = 1631120
SLACK = 2.0


def box() -> BoxScore:
    return read_box_score(game_file(SPURS_ROCKETS, "boxscoretraditionalv3"))


def rotation() -> Rotation:
    return read_rotation(game_file(SPURS_ROCKETS, "gamerotation"))


def stats() -> StatsLog:
    return read_stats_events(game_file(SPURS_ROCKETS, SECOND_PLAY_BY_PLAY))


def lines() -> list[TeamLine]:
    """Each team's points, with the summary's lines for the Spurs: 12 team rebounds, no team
    turnovers."""
    away, home = box().teams
    return [
        TeamLine(away.team_id, away.counts["points"], (39, 31, 22, 14), 12, 0),
        TeamLine(home.team_id, home.counts["points"], None, None, None),
    ]


def log(change: Change | None = None) -> EventLog:
    feed = game_file(SPURS_ROCKETS, PLAY_BY_PLAY, LIVE)
    if change is None:
        return read_events(feed)

    def on_actions(whole: Any) -> None:
        change(whole["game"]["actions"])

    return read_events(changed(feed, on_actions))


def failed(tables: EventTables) -> dict[str, Any]:
    return {check.name: check.detail for check in tables.checks if not check.ok}


def rows(tables: EventTables) -> list[int]:
    return [
        len(table)
        for table in (tables.events, tables.possessions, tables.chances, tables.stints, tables.stint_players)
    ]


def drop_a_substitution(actions: list[dict[str, Any]]) -> None:
    actions.remove(next(one for one in actions if one["actionType"] == "substitution"))


def test_a_game_that_passes_every_step_gives_its_rows() -> None:
    tables = game_events.build(log(), box(), rotation(), lines(), stats(), [], SLACK)

    assert (tables.held_at_step, tables.message, failed(tables)) == (None, None, {})
    assert (tables.has_spells, tables.feed_spells) == (True, None)
    assert [check.name for check in tables.checks] == [
        "spells_source",
        "spells_agree",
        "on_floor",
        "alternation",
        "stints",
        "team_points",
        "team_rebounds",
        "team_turnovers",
        "possession_points",
        "chance_coverage",
        "feed_view",
        "scoring_plays",
    ]
    assert tables.checks[0].detail == "rotation"
    assert rows(tables) == [576, 196, 227, 35, 350]


def test_the_rows_name_each_other_by_the_game_and_their_order_in_it() -> None:
    tables = game_events.build(log(), box(), rotation(), lines(), stats(), [], SLACK)

    assert game_events.numbered("0022500615", 7) == "0022500615-007"
    # A stint: its ID, the game, its order, its time, each five and its key, and what it counts.
    assert tables.stints[0] == (
        "0022500615-001",
        "0022500615",
        1,
        0.0,
        340.0,
        [201142, 1629006, 1630578, 1631095, 1641708],
        [203084, 1628368, 1630577, 1641705, 1642264],
        "201142-1629006-1630578-1631095-1641708",
        "203084-1628368-1630577-1641705-1642264",
        *(11, 11, 15, 16, 0),
    )
    assert tables.stint_players[0] == ("0022500615-001", "0022500615", 201142, ROCKETS, True)
    assert tables.stint_players[5] == ("0022500615-001", "0022500615", 203084, SPURS, False)
    # A possession, in its stint, and its one chance: a missed three the defense rebounded.
    assert tables.possessions[0] == (
        "0022500615-001",
        "0022500615",
        "0022500615-001",
        *(1, 0.0, 23.0, SPURS, ROCKETS, "period_start", "missed_fg"),
        *(0, 1, 1, 0, 0, 0, 0, False),
    )
    assert tables.chances[0] == (
        "0022500615-001-1",
        "0022500615-001",
        "0022500615",
        "0022500615-001",
        *(1, 0.0, 20.0, "period_start", "missed_fg", 1642264, "above_break_three", 3, False, False),
        *(None, None, None, None, None, [], 0, 0, "defensive", 1630578, False, False),
    )
    # An action carries its possession and its stint, and the feed's other fields as JSON.
    first = tables.events[0]
    assert first[:6] == ("0022500615", 2, 20000, 1, 720.0, 0.0)
    assert first[-4:] == (
        "0022500615-001",
        "0022500615-001",
        "Period Start",
        '{"edited": "2026-01-21T01:35:08Z"}',
    )
    assert tables.events[-1][-4:-2] == ("0022500615-196", "0022500615-035")
    assert tables.possessions[-1][:3] == ("0022500615-196", "0022500615", "0022500615-035")
    assert tables.chances[-1][:4] == ("0022500615-196-1", "0022500615-196", "0022500615", "0022500615-035")
    # Every ID is used once.
    for table in (tables.stints, tables.possessions, tables.chances):
        assert len({row[0] for row in table}) == len(table)


def test_a_player_who_plays_from_the_bench_holds_the_game_at_the_floor() -> None:
    def from_the_bench(actions: list[dict[str, Any]]) -> None:
        for one in actions:
            if one["actionType"] == "2pt" and one["teamId"] == SPURS:
                one["personId"] = ON_THE_BENCH

    tables = game_events.build(log(from_the_bench), box(), rotation(), lines(), stats(), [], SLACK)

    assert tables.held_at_step == "on_floor"
    assert tables.message == (
        "A player shoots, rebounds, fouls or loses the ball while off the floor: actions 10, 30, 38, 47, "
        "56 and 50 more."
    )
    assert failed(tables)["on_floor"] == [10, 30, 38, 47, 56]
    # The later steps are run all the same, so one load says everything that is wrong.
    assert failed(tables)["scoring_plays"] == [56, 115, 131, 144, 152]
    assert rows(tables) == [0, 0, 0, 0, 0]


def test_lines_of_the_corrections_file_accept_actions_from_off_the_floor_one_by_one() -> None:
    def one_from_the_bench(actions: list[dict[str, Any]]) -> None:
        next(one for one in actions if one["actionNumber"] == 10)["personId"] = ON_THE_BENCH

    feed = log(one_from_the_bench)
    assert failed(game_events.build(feed, box(), rotation(), lines(), None, [], SLACK))["on_floor"] == [10]
    line = correction(SPURS_ROCKETS, "waive", check="on_floor", action=10)
    hand = Hand(read_corrections(line.encode()).of(SPURS_ROCKETS.game_id))

    tables = game_events.build(feed, box(), rotation(), lines(), None, [], SLACK, hand)

    assert Check("on_floor", True, {"waived": [10]}) in tables.checks
    assert tables.held_at_step is None and rows(tables)[0] == 576
    assert hand.unused() == []


def test_possessions_that_do_not_alternate_hold_the_game_at_the_possessions() -> None:
    def lose_a_turnover(actions: list[dict[str, Any]]) -> None:
        actions.remove(next(one for one in actions if one["actionType"] == "turnover"))

    tables = game_events.build(log(lose_a_turnover), box(), rotation(), lines(), stats(), [], SLACK)

    assert tables.held_at_step == "possessions"
    assert tables.message == "Possessions don't alternate between the teams within a period: actions 10."
    assert failed(tables)["alternation"] == {"breaks_at_actions": [10], "breaks": 1, "same_team_twice": 0}
    assert rows(tables) == [0, 0, 0, 0, 0]


def test_a_count_that_differs_holds_the_game_at_the_box_score_test() -> None:
    wrong = [replace(lines()[0], team_rebounds=13), lines()[1]]

    tables = game_events.build(log(), box(), rotation(), wrong, stats(), [], SLACK)

    assert (tables.held_at_step, tables.message) == (
        "box_score_test",
        "The box score test fails: team_rebounds.",
    )
    assert failed(tables) == {"team_rebounds": {str(SPURS): [13, 12]}}
    assert rows(tables) == [0, 0, 0, 0, 0]


def test_a_check_an_earlier_step_failed_holds_the_game_at_the_box_score_test_too() -> None:
    tables = game_events.build(log(), box(), rotation(), lines(), stats(), ["event_counts"], SLACK)

    assert (tables.held_at_step, tables.message) == (
        "box_score_test",
        "The box score test fails: event_counts.",
    )
    assert rows(tables) == [0, 0, 0, 0, 0]


def test_the_scoring_plays_are_compared_only_where_the_second_play_by_play_is_used() -> None:
    tables = game_events.build(log(), box(), rotation(), lines(), None, [], SLACK)

    assert tables.held_at_step is None
    assert "scoring_plays" not in [check.name for check in tables.checks]


def test_a_game_with_no_usable_rotation_takes_its_spells_from_the_play_by_play() -> None:
    tables = game_events.build(log(), box(), None, lines(), stats(), [], SLACK)

    assert (tables.held_at_step, failed(tables), tables.has_spells) == (None, {}, True)
    assert tables.checks[0] == Check("spells_source", True, "play_by_play")
    # There is nothing to compare the spells with.
    assert "spells_agree" not in [check.name for check in tables.checks]
    assert tables.feed_spells is not None and len(tables.feed_spells.spells) == 79
    assert rows(tables) == [576, 196, 227, 35, 350]
    assert tables.stints == game_events.build(log(), box(), rotation(), lines(), stats(), [], SLACK).stints


def test_spells_from_the_play_by_play_must_put_five_a_side_on_the_floor() -> None:
    tables = game_events.build(log(drop_a_substitution), box(), None, lines(), stats(), [], SLACK)

    assert (tables.has_spells, tables.feed_spells, tables.held_at_step) == (False, None, None)
    assert failed(tables) == {
        "play_by_play_spells": ["the home team doesn't have five players on the floor for 192.0 seconds"]
    }
    assert rows(tables) == [0, 0, 0, 0, 0]


def test_spells_from_the_play_by_play_must_match_the_box_scores_minutes() -> None:
    # The feed's times are whole seconds and the box score's minutes are rounded, so with no slack at
    # all a dozen players are off by a fraction.
    tables = game_events.build(log(), box(), None, lines(), stats(), [], 0.0)

    assert not tables.has_spells
    assert failed(tables) == {
        "play_by_play_spells": ["12 players' time on the floor isn't their box score minutes"]
    }


def test_a_feed_that_disagrees_with_the_rotation_is_reported_and_the_rotation_is_used() -> None:
    tables = game_events.build(log(drop_a_substitution), box(), rotation(), lines(), stats(), [], SLACK)

    assert failed(tables) == {"spells_agree": {"seconds_apart": 192.0, "changes_with_no_substitution": 1}}
    assert tables.held_at_step is None
    assert rows(tables) == [575, 196, 227, 35, 350]
