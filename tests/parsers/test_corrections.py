"""The corrections kept by hand: reading the file, and one game's lines put on a few actions."""

from pathlib import Path
from typing import Any

import pytest

from swish.parsers.corrections import Corrections, Hand, read_corrections
from swish.parsers.errors import ParserError
from swish.parsers.sources.events import EventLog
from tests.helpers import repo_paths
from tests.parsers.helpers import correction
from tests.parsers.plays import AWAY, HOME, Play

# The game a Play writes.
GAME = "0029900001"
OTHER_GAME = "0022500615"


def read(*lines: str) -> Corrections:
    return read_corrections("\n".join(lines).encode())


def hand(*lines: str) -> Hand:
    return Hand(read(*lines).of(GAME))


def order(log: EventLog) -> list[int]:
    return [event.action_number for event in log.events]


def scores(log: EventLog) -> list[tuple[int, int]]:
    """The score after each action, home team first."""
    return [(event.home_score, event.away_score) for event in log.events]


# --- the file


def test_the_projects_own_corrections_file_reads(home: Path) -> None:
    file = repo_paths(home).corrections_file

    lines = read_corrections(file.read_bytes())

    assert len(lines) > 0
    assert all(line.why.endswith(".") for game in lines.by_game.values() for line in game)


def test_a_file_is_read_by_game_and_in_its_own_order() -> None:
    lines = read(
        correction(GAME, "waive", "The first.", check="alternation", action=7),
        correction(OTHER_GAME, "drop", action=9, says="A turnover"),
        correction(GAME, "reorder", action=4, says="A tip", before=3),
        correction(GAME, "waive", check="event_counts", player=101, count="tov", box=2, actions=3),
    )

    assert len(lines) == 4
    assert [line.kind for line in lines.of(GAME)] == ["waive", "reorder", "waive"]
    first, second, third = lines.of(GAME)
    assert (first.game_id, first.why, first["check"], first["action"]) == (
        GAME,
        "The first.",
        "alternation",
        7,
    )
    # A key the line doesn't have reads as nothing.
    assert first["says"] is None
    assert first.as_json() == {"kind": "waive", "check": "alternation", "action": 7, "why": "The first."}
    assert first.name == "the waive line for alternation, action 7"
    assert second.name == "the reorder line for action 4"
    assert third.name == "the waive line for event_counts, player 101, count tov"
    assert [line.name for line in lines.of(OTHER_GAME)] == ["the drop line for action 9"]
    assert lines.of("0022500616") == ()


def test_a_file_with_no_lines_has_no_corrections() -> None:
    assert len(read_corrections(b"# Nothing yet.\n")) == 0


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (
            '[[correction]]\nkind = "drop"\naction = 9\nsays = "A turnover"\nwhy = "A reason."',
            'Line 1 of the corrections file has no "game".',
        ),
        (
            correction("22500615", "drop", action=9, says="A turnover"),
            'Line 1 of the corrections file names game "22500615", which is not a game ID.',
        ),
        (
            correction(GAME, "drop", why="", action=9, says="A turnover"),
            'Line 1 of the corrections file has no "why".',
        ),
        (
            correction(GAME, "swap", action=9, says="A turnover"),
            'Line 1 of the corrections file is of kind "swap". The kinds are: reorder, set, drop, add, '
            "waive.",
        ),
        (
            correction(GAME, "drop", action=9, says="A turnover", field="team_id"),
            'Line 1 of the corrections file, a drop line, has "field", which a drop line doesn\'t take.',
        ),
        (
            correction(GAME, "drop", action="9", says="A turnover"),
            'Line 1 of the corrections file: "action" takes a whole number.',
        ),
        (
            correction(GAME, "reorder", action=9, before=7),
            'Line 1 of the corrections file, a reorder line, has no "says".',
        ),
        (
            correction(GAME, "reorder", action=9, says="A turnover"),
            'Line 1 of the corrections file, a reorder line, needs one of "before" and "after".',
        ),
        (
            correction(GAME, "reorder", action=9, says="A turnover", before=7, after=6),
            'Line 1 of the corrections file, a reorder line, needs one of "before" and "after".',
        ),
        (
            correction(GAME, "set", action=9, says="A turnover", field="clock", to=12),
            'Line 1 of the corrections file: "clock" is not a field a line can set. They are: action_type, '
            "sub_type, team_id, player_id, assist_player_id, block_player_id, steal_player_id, "
            "foul_drawn_player_id, shot_value, is_made, qualifiers.",
        ),
        (
            correction(GAME, "set", action=9, says="A turnover", field="team_id", to="HOU"),
            'Line 1 of the corrections file: "team_id" takes a whole number.',
        ),
        (
            correction(GAME, "set", action=9, says="A turnover", field="is_made", to=1),
            'Line 1 of the corrections file: "is_made" takes true or false.',
        ),
        (
            correction(GAME, "set", action=9, says="A turnover", field="action_type", to="drone"),
            'Line 1 of the corrections file: "drone" is not a type of action.',
        ),
        (
            correction(GAME, "add", action=900, after=9, new={"team_id": HOME}),
            'Line 1 of the corrections file: the new action has no "action_type".',
        ),
        (
            correction(
                GAME, "add", action=900, after=9, new={"action_type": "turnover", "player_id": "Sengun"}
            ),
            'Line 1 of the corrections file: "player_id" takes a whole number.',
        ),
        (
            correction(GAME, "waive", check="team_points", team=HOME, box=100, actions=99),
            'Line 1 of the corrections file: "team_points" is not a check a line can waive. They are: '
            "on_floor, alternation, event_counts, team_rebounds, team_turnovers.",
        ),
        (
            correction(GAME, "waive", check="alternation", action=9, team=HOME),
            "Line 1 of the corrections file: a waiver for alternation takes action.",
        ),
        (
            correction(GAME, "waive", check="event_counts", player=101, count="tov"),
            "Line 1 of the corrections file: a waiver for event_counts takes player, count, box, actions.",
        ),
        (
            correction(GAME, "drop", action=9, says="A turnover") * 2,
            "Line 2 of the corrections file is there twice.",
        ),
        (
            correction(GAME, "drop", action=9, says="A turnover") + '\n[other]\nkey = "value"',
            "The corrections file holds [[correction]] lines and nothing else.",
        ),
    ],
)
def test_a_line_that_is_not_written_right_stops_the_whole_file(line: str, problem: str) -> None:
    with pytest.raises(ParserError) as raised:
        read(correction(OTHER_GAME, "waive", check="alternation", action=7), line)

    # The line is counted from the top of the file, after the good one before it.
    assert str(raised.value) == problem.replace("Line 2", "Line 3").replace("Line 1", "Line 2")


def test_a_file_that_is_not_toml_cannot_be_read() -> None:
    with pytest.raises(ParserError, match=r"^The corrections file can't be read: "):
        read_corrections(b'[[correction]]\ngame = "0029900001\n')


# --- reorder


def out_of_order() -> tuple[Play, int, int, int]:
    """A miss, its rebound and a basket, where the feed lists the rebound before the miss."""
    play = Play()
    play.start()
    play.tip(AWAY)
    miss = play.miss(AWAY, at=700, description="A miss")
    rebound = play.rebound(HOME, "defensive", at=698, description="A rebound")
    make = play.make(HOME, at=690, description="A basket")
    play.end()
    play.actions[rebound - 1]["orderNumber"] = play.actions[miss - 1]["orderNumber"] - 5000
    return play, miss, rebound, make


@pytest.mark.parametrize("beside", ["after", "before"])
def test_a_reorder_line_moves_an_action_before_or_after_another(beside: str) -> None:
    play, miss, rebound, make = out_of_order()
    assert order(play.log()) == [1, 2, rebound, miss, make, 6]
    placed_by: dict[str, Any] = {beside: miss if beside == "after" else make}
    lines = hand(correction(GAME, "reorder", action=rebound, says="A rebound", **placed_by))

    log = lines.reorder(play.log())

    assert order(log) == [1, 2, miss, rebound, make, 6]
    # The action takes an order number between its new neighbours', so it stays there.
    assert [event.order_number for event in log.events][2:5] == [30000, 40000, 50000]
    assert (lines.used, lines.unused()) == (1, [])
    [entry] = lines.log()
    assert (entry["from"], entry["action"], entry["fix"], entry["used"]) == (
        "corrections",
        rebound,
        "reorder",
        True,
    )
    assert (entry["was"], entry["now"]) == (25000, 40000)
    assert entry["line"] == lines.lines[0].as_json()


def test_an_action_can_be_moved_to_the_end() -> None:
    play, miss, rebound, _ = out_of_order()
    lines = hand(correction(GAME, "reorder", action=miss, says="A miss", after=6))

    log = lines.reorder(play.log())

    assert order(log) == [1, 2, rebound, 5, 6, miss]
    assert log.events[-1].order_number == 60001


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (
            correction(GAME, "reorder", action=4, says="A board", after=3),
            'the reorder line for action 4: action 4 now reads "A rebound"',
        ),
        (
            correction(GAME, "reorder", action=40, says="A rebound", after=3),
            "the reorder line for action 40: action 40 is not in the play-by-play",
        ),
        (
            correction(GAME, "reorder", action=4, says="A rebound", after=30),
            "the reorder line for action 4: action 30, which it is placed by, is not in the play-by-play",
        ),
    ],
)
def test_a_reorder_line_that_no_longer_fits_the_feed_moves_nothing(line: str, problem: str) -> None:
    play, _, _, _ = out_of_order()
    lines = hand(line)

    log = lines.reorder(play.log())

    assert order(log) == order(play.log())
    assert (lines.used, lines.unused()) == (0, [problem])
    # Why it wasn't used is logged once every step has run.
    assert "problem" not in lines.log()[0]
    lines.finished = True
    assert lines.log()[0]["problem"] == problem.split(": ", 1)[1]
    assert lines.log()[0]["used"] is False


def test_an_action_is_not_moved_where_the_feeds_order_numbers_leave_no_room() -> None:
    play, miss, rebound, make = out_of_order()
    # The miss and the basket have one order number, and are told apart by their action numbers.
    play.actions[make - 1]["orderNumber"] = play.actions[miss - 1]["orderNumber"]
    play.actions[rebound - 1]["actionNumber"] = rebound = 9
    lines = hand(correction(GAME, "reorder", action=rebound, says="A rebound", after=miss))

    log = lines.reorder(play.log())

    assert order(log) == [1, 2, rebound, miss, make, 6]
    assert lines.unused() == [
        "the reorder line for action 9: the feed's order numbers leave no room beside action 3"
    ]


def test_a_game_with_no_reorder_lines_keeps_its_feed_as_it_came() -> None:
    play, _, _, _ = out_of_order()
    log = play.log()

    assert Hand().reorder(log) is log
    assert hand(correction(GAME, "waive", check="alternation", action=5)).reorder(log) is log
    assert not Hand() and Hand().log() == []


# --- set, drop and add


def three_baskets() -> tuple[Play, int, int, int]:
    play = Play()
    play.start()
    play.tip(AWAY)
    first = play.make(AWAY, 3, at=700, description="A three")
    second = play.make(HOME, at=690, description="A basket")
    third = play.make(AWAY, at=680, description="Another basket")
    play.end()
    return play, first, second, third


def test_a_set_line_changes_one_field_of_an_action() -> None:
    play, _, second, _ = three_baskets()
    lines = hand(
        correction(GAME, "set", action=second, says="A basket", field="shot_value", to=3),
        correction(GAME, "set", action=second, says="A basket", field="qualifiers", to=["fastbreak"]),
    )

    log = lines.change(play.log(), HOME, AWAY)

    changed = log.events[second - 1]
    assert (changed.shot_value, changed.qualifiers) == (3, ("fastbreak",))
    # The score after each action is counted again.
    assert scores(log)[2:] == [(0, 3), (3, 3), (3, 5), (3, 5)]
    assert [(entry["fix"], entry["was"], entry["now"]) for entry in lines.log()] == [
        ("set", 2, 3),
        ("set", [], ["fastbreak"]),
    ]
    assert lines.used == 2


def test_a_drop_line_removes_an_action() -> None:
    play, first, second, third = three_baskets()
    lines = hand(correction(GAME, "drop", action=second, says="A basket"))

    log = lines.change(play.log(), HOME, AWAY)

    assert order(log) == [1, 2, first, third, 6]
    assert scores(log)[2:] == [(0, 3), (0, 5), (0, 5)]
    assert [(entry["fix"], entry["was"], entry["now"]) for entry in lines.log()] == [
        ("drop", "A basket", None)
    ]


def test_an_add_line_puts_in_an_action_at_the_moment_of_the_one_beside_it() -> None:
    play, first, second, third = three_baskets()
    new = {
        "action_type": "shot",
        "sub_type": "layup",
        "team_id": HOME,
        "player_id": 102,
        "assist_player_id": 103,
        "shot_value": 2,
        "is_made": True,
        "description": "A layup",
    }
    lines = hand(correction(GAME, "add", action=900, after=second, new=new))

    log = lines.change(play.log(), HOME, AWAY)

    assert order(log) == [1, 2, first, second, 900, third, 6]
    added, beside = log.events[4], log.events[3]
    assert (added.period, added.clock_seconds, added.elapsed_seconds) == (1, 690.0, 30.0)
    assert beside.order_number < added.order_number < log.events[5].order_number
    assert (added.team_id, added.player_id, added.assist_player_id) == (HOME, 102, 103)
    assert (added.action_type, added.sub_type, added.points) == ("shot", "layup", 2)
    assert (added.description, added.extra) == ("A layup", {"added_from": "corrections"})
    assert scores(log)[2:] == [(0, 3), (2, 3), (4, 3), (4, 5), (4, 5)]
    assert [(entry["action"], entry["was"], entry["now"]) for entry in lines.log()] == [
        (900, None, "A layup")
    ]


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (
            correction(GAME, "set", action=4, says="A layup", field="shot_value", to=3),
            'the set line for action 4: action 4 now reads "A basket"',
        ),
        (
            correction(GAME, "drop", action=40, says="A basket"),
            "the drop line for action 40: action 40 is not in the play-by-play",
        ),
        (
            correction(GAME, "add", action=4, after=3, new={"action_type": "turnover"}),
            "the add line for action 4: action 4 is already in the play-by-play",
        ),
        (
            correction(GAME, "add", action=900, before=30, new={"action_type": "turnover"}),
            "the add line for action 900: action 30, which it is placed by, is not in the play-by-play",
        ),
    ],
)
def test_a_line_that_no_longer_fits_the_actions_changes_nothing(line: str, problem: str) -> None:
    play, _, _, _ = three_baskets()
    lines = hand(line)
    log = play.log()

    assert lines.change(log, HOME, AWAY) is log
    assert (lines.used, lines.unused()) == (0, [problem])


# --- waive


def test_a_waiver_accepts_the_one_difference_it_names_with_the_same_two_numbers() -> None:
    lines = hand(
        correction(GAME, "waive", check="event_counts", player=101, count="tov", box=2, actions=3),
        correction(GAME, "waive", check="event_counts", player=102, count="ast", box=5, actions=4),
        correction(GAME, "waive", check="team_turnovers", team=HOME, box=0, actions=1),
    )

    found = {(101, "tov"): (2, 3), (101, "pf"): (4, 5), (102, "ast"): (6, 4)}

    # The second line's numbers are no longer the ones found, and the third is for another check.
    assert lines.waive("event_counts", found) == {(101, "tov")}
    assert lines.waive("team_turnovers", {(HOME,): (0, 1), (AWAY,): (0, 1)}) == {(HOME,)}
    assert lines.waive("team_rebounds", {(HOME,): (0, 1)}) == set()
    assert lines.used == 2
    assert lines.unused() == [
        "the waive line for event_counts, player 102, count ast: the test no longer finds that difference"
    ]
    assert [(entry["fix"], entry["action"], entry["used"]) for entry in lines.log()] == [
        ("waive", None, True),
        ("waive", None, False),
        ("waive", None, True),
    ]
    # A waiver changes nothing, so it logs nothing as changed.
    assert all("was" not in entry for entry in lines.log())


def test_a_waiver_at_an_action_takes_that_action_out_of_the_ones_a_check_found() -> None:
    lines = hand(
        correction(GAME, "waive", check="alternation", action=7),
        correction(GAME, "waive", check="on_floor", action=9),
    )

    assert lines.waive_actions("alternation", [5, 7, 9]) == [5, 9]
    assert lines.waive_actions("on_floor", [5, 7]) == [5, 7]
    assert lines.unused() == [
        "the waive line for on_floor, action 9: the test no longer finds that difference"
    ]
