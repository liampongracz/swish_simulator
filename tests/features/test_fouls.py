"""Foul-trouble policy (E6): how often a player sits after a foul, on made-up games."""

from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.features.fouls import (
    CAUTION_K,
    FoulTrouble,
    caution_of,
    cell_of,
    charged_name,
    fouls_counted,
    held_counted,
    step_of,
    trouble_table,
)
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, add_foul, add_game, batch, database
from tests.features.test_rotations import (
    BOSTON,
    GAME,
    GAME_DAY,
    STARTERS,
    WHOLE,
    add_rotation,
    build,
    without,
)

SIXTH = 16


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def test_a_fouls_step_and_cell() -> None:
    # 95 seconds in is the fourth step of the first quarter, and a foul as a quarter ends is in
    # that quarter's last step whichever period the feed gives it.
    assert step_of(1, 95.0) == 3 and step_of(1, 720.0) == 23 and step_of(2, 720.0) == 24
    assert step_of(4, 2880.0) == 95
    # A second foul at step 3 has ten and a half minutes of the first quarter left.
    assert cell_of(2, 3) == (1, 0, 2)
    assert cell_of(4, 60) == (3, 2, 2) and cell_of(4, 63) == (3, 2, 1) and cell_of(5, 93) == (4, 3, 0)


def test_a_foul_is_counted_with_whether_the_player_sat() -> None:
    # 15 goes off for the sixth man two minutes in, and the five are back for the second quarter.
    on = [list(STARTERS)] * 4 + [sorted(without(STARTERS, 15, SIXTH))] * 20 + [list(STARTERS)] * 72
    fouls = [
        (1, 40.0, 15),  # his first, at step 1: still on at step 3
        (1, 95.0, 15),  # his second, at step 3: off at step 5
        (1, 100.0, 11),  # 11's first: he stays on
        (1, 300.0, 15),  # 15 is on the bench: not counted, but it is his third
        (1, 700.0, 11),  # one step of the quarter left: not counted
        (2, 800.0, 15),  # his fourth, back on the floor, and he stays on
        (2, 900.0, 15),  # his fifth
        (2, 1000.0, 15),  # his sixth puts him out, which isn't the table's to say
        (5, 2900.0, 12),  # overtime
    ]
    assert fouls_counted(on, fouls) == [
        (15, 1, 1, False),
        (15, 2, 3, True),
        (11, 1, 3, False),
        (15, 4, 26, False),
        (15, 5, 30, False),
    ]


def test_a_players_steps_and_fouls_are_counted_by_how_many_he_held() -> None:
    # The game of the test before: 15 sits from step 4 to the second quarter.
    on = [list(STARTERS)] * 4 + [sorted(without(STARTERS, 15, SIXTH))] * 20 + [list(STARTERS)] * 72
    fouls = [
        (1, 40.0, 15),  # step 1: charged holding none
        (1, 95.0, 15),  # step 3: holding one
        (1, 100.0, 11),  # step 3: 11 holding none
        (1, 300.0, 15),  # step 12, on the bench: his third, charged to nobody on the floor
        (1, 700.0, 11),  # step 23: 11 holding one
        (2, 800.0, 15),  # step 26: holding three
        (2, 900.0, 15),  # step 30: holding four
        (2, 1000.0, 15),  # step 33: his sixth, charged holding five
        (5, 2900.0, 12),  # overtime isn't counted
    ]
    counted = held_counted(on, fouls)
    # A step counts for the fouls held as it began: 15 holds none at steps 0 and 1, one at 2 and 3,
    # three from 24 to 26, four from 27 to 30 and five from 31 to 33. After his sixth he holds no
    # count that can be charged again.
    assert counted[15] == ([2, 2, 0, 3, 4, 3], [1, 1, 0, 1, 1, 1])
    assert counted[11] == ([4, 20, 72, 0, 0, 0], [1, 1, 0, 0, 0, 0])
    assert counted[12] == ([96, 0, 0, 0, 0, 0], [0] * 6)
    assert counted[SIXTH] == ([20, 0, 0, 0, 0, 0], [0] * 6)


def test_caution_sets_the_fouls_of_players_holding_each_count_against_their_own_rates() -> None:
    by_player = {
        # 12 fouls in 200 steps: 0.06 a step, so 6 expected holding none and 6 holding one.
        1: ([100, 100, 0, 0, 0, 0], [10, 2, 0, 0, 0, 0]),
        # 0.02 a step: 1 and 1.
        2: ([50, 50, 0, 0, 0, 0], [1, 1, 0, 0, 0, 0]),
        # Never on the floor: nothing.
        3: ([0] * 6, [0] * 6),
    }
    caution = caution_of(by_player)
    assert caution[0] == pytest.approx(((11 + CAUTION_K) / (7 + CAUTION_K), 7.0))
    assert caution[1] == pytest.approx(((3 + CAUTION_K) / (7 + CAUTION_K), 7.0))
    # A count nobody held is 1, with nothing behind it.
    assert caution[4] == (1.0, 0.0)
    assert charged_name(4) == "charged_holding_4"


def test_a_cell_is_pulled_toward_its_fouls_and_periods_share() -> None:
    counted = {(0, 0, 2): (90, 9), (1, 0, 2): (30, 24), (1, 0, 1): (10, 4), (1, 1, 2): (60, 12)}
    table = trouble_table(counted, 10)
    assert (table.within, table.minutes_left) == (2, (0.0, 3.0, 6.0))
    assert table.fouls[1][0] == (0, 10, 30) and table.fouls[0][0] == (0, 0, 90)
    # Second fouls: 40 of 100 sat, and in the first quarter 28 of 40, pulled to 32 of 50.
    assert table.sat[1][0][2] == pytest.approx((24 + 10 * 0.64) / 40, abs=1e-6)
    assert table.sat[1][0][1] == pytest.approx((4 + 10 * 0.64) / 20, abs=1e-6)
    # A cell nothing was counted in has its period's share, and a period with nothing its foul's.
    assert table.sat[1][0][0] == pytest.approx(0.64, abs=1e-6)
    assert table.sat[1][3][0] == pytest.approx(0.4, abs=1e-6)
    # A foul never counted has nothing, and the share over every later foul leaves the first out.
    assert table.sat[4][0] == (0.0, 0.0, 0.0)
    assert table.overall == pytest.approx(0.4, abs=1e-6)
    assert table.sat[0][0][2] == pytest.approx((9 + 10 * 0.1) / 100, abs=1e-6)


def add_trouble(paths: Paths, game_id: str, day: date) -> None:
    """A game at the Lakers in which 15 picks up his second foul three minutes in and sits until
    the second quarter, and 11 fouls once and stays on."""
    with batch(paths):
        add_game(paths, game_id, day, CELTICS, LAKERS, score=(100, 110))
        sat = [(0.0, STARTERS), (200.0, without(STARTERS, 15, SIXTH)), (720.0, STARTERS)]
        add_rotation(paths, game_id, sat, WHOLE[BOSTON[0]])
        add_foul(paths, game_id, 1, LAKERS, 15, 40.0)
        add_foul(paths, game_id, 2, LAKERS, 15, 185.0, kind="shooting")
        add_foul(paths, game_id, 3, LAKERS, 11, 190.0, kind="charge")
        add_foul(paths, game_id, 4, LAKERS, 11, 195.0, kind="technical")
        add_foul(paths, game_id, 5, CELTICS, 31, 1500.0)


def test_foul_trouble_is_the_leagues_as_of_monday(paths: Paths) -> None:
    add_trouble(paths, "0022500500", date(2026, 1, 10))
    # One played on Monday the 19th isn't read until the next Monday's fit.
    add_trouble(paths, "0022500600", date(2026, 1, 19))
    context = build(paths, feature="E6", k=0)
    assert context.number("E6", "late_minutes") == 5.0
    table = context.table("E6", FoulTrouble)
    assert table is not None
    # Two first fouls with six minutes or more of the first quarter left, after neither of which
    # the player sat, a second after which he did, and Boston's first in the third quarter.
    assert table.fouls[0][0] == (0, 0, 2) and table.sat[0][0][2] == 0.0
    assert table.fouls[1][0] == (0, 0, 1) and table.sat[1][0][2] == 1.0
    assert table.fouls[0][2] == (0, 0, 1)
    assert sum(count for by_period in table.fouls for bands in by_period for count in bands) == 4
    assert table.overall == 1.0
    # With it, how often a player holding each count is charged with another against his own rate.
    for held in range(6):
        assert context.number("E6", charged_name(held)) is not None
    # 15 was charged with his first holding none on the floor, and his second holding one.
    assert context.number("E6", charged_name(0)) != 1.0


def test_with_no_foul_loaded_only_the_late_minutes_are_given(paths: Paths) -> None:
    add_game(paths, "0022500500", date(2026, 1, 10), CELTICS, LAKERS)
    context = build(paths, feature="E6")
    assert context.table("E6", FoulTrouble) is None
    assert [(value.name, value.number) for value in context.of("E6")] == [("late_minutes", 5.0)]
