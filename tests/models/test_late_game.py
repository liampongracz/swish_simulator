"""Late-game tactics: fouls on purpose, the clock and two-for-ones, by the spot and by the coach."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, Value, tables
from swish.models import late_game
from tests.features.helpers import LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.simulator import helpers

TEAMS = (NUGGETS, LAKERS)
HOME, AWAY = np.array([0]), np.array([1])


def context(*values: Value, table: bool = True) -> Context:
    found = context_of(GAME, eastern(GAME.game_date, 17), values, stage=3)
    laid = helpers.late_game(
        fouled=0.4, again=0.7, later=0.2, pace=(0.9, 1.0, 1.2), fourth=(1.02, 1.04, 1.06),
        quarters=(0.97, 0.98, 0.99), two_for_one=0.6,
    )  # fmt: skip
    return replace(found, tables=(tables.given("E7", laid),) if table else ())


def read(**ratios: float) -> late_game.LateGame:
    """The made-up league's, with Denver's ratios as ``ratios`` has them."""
    found = late_game.late_game_of(
        context(*(Value("E7", f"{name}_ratio", team_id=NUGGETS, number=one) for name, one in ratios.items())),
        TEAMS,
    )
    assert found is not None
    return found


def test_a_context_without_the_table_has_no_late_game() -> None:
    assert late_game.late_game_of(context(table=False), TEAMS) is None


def test_a_defense_that_trails_late_fouls_on_purpose_by_its_coachs_habit() -> None:
    given = read(intentional_foul=1.5)
    margins = np.array([3, 3, 3, 0, -3, 12, 40])
    left = np.array([30.0, 90.0, 121.0, 30.0, 30.0, 30.0, 30.0])

    def share(side: np.ndarray) -> list[float]:
        found: list[float] = late_game.on_purpose(given, np.repeat(side, 7), margins, left).tolist()
        return found

    # Up by three with 30 seconds left, and in no other of these spots.
    assert share(HOME) == pytest.approx([0.6, 0, 0, 0, 0, 0, 0])
    assert share(AWAY) == pytest.approx([0.4, 0, 0, 0, 0, 0, 0])
    average = late_game.of_the_league(given)
    assert late_game.on_purpose(average, HOME, np.array([3]), np.array([30.0])) == pytest.approx([0.4])
    # However keen the coach, no foul is sure.
    keen = read(intentional_foul=9.0)
    assert late_game.on_purpose(keen, HOME, np.array([3]), np.array([30.0]))[0] < 1.0


def test_a_foul_on_purpose_comes_soon_and_before_the_horn() -> None:
    given = read()
    drawn = (np.arange(20_000) + 0.5) / 20_000
    for left, average in ((30.0, 2.0), (90.0, 3.0)):
        after = late_game.seconds_to_foul(given, np.full(drawn.size, left), drawn)
        assert after.mean() == pytest.approx(average, abs=0.01)
        assert after.min() >= 0 and after.max() <= given.quick_seconds
    assert late_game.seconds_to_foul(given, np.full(drawn.size, 1.0), drawn).max() == 1.0
    assert late_game.again(given, np.array([30.0, 90.0])).tolist() == [0.7, 0.0]


def test_the_other_fouls_of_those_spots_are_as_many_as_the_league_has_there() -> None:
    given = read()
    margins, left = np.array([3, 12, 0, 3]), np.array([30.0, 100.0, 30.0, 130.0])
    more, there = late_game.more_fouls(given, margins, left, 0.08)
    assert there.tolist() == [True, True, False, False]
    odds = 0.08 / 0.92 * np.exp(more)
    assert (odds / (1 + odds)).tolist() == pytest.approx([0.2, 0.2, 0.08, 0.08])
    assert not late_game.more_fouls(given, margins, left, 0.0)[0].any()


def test_a_team_ahead_milks_the_clock_by_its_coachs_habit_and_one_behind_hurries() -> None:
    given = read(clock_milk=1.1)
    margins = np.array([5, -5, 0, 5, 5, 40])
    left = np.array([200.0, 200.0, 200.0, 301.0, 24.0, 200.0])

    def times(side: np.ndarray) -> list[float]:
        found: list[float] = late_game.pace(given, 4, np.repeat(side, 6), margins, left).tolist()
        return found

    # Not within the last shot clock, or at a margin of garbage time. Before the last five minutes the
    # pace is the league's for the fourth quarter.
    assert times(HOME) == pytest.approx([1.32, 0.9, 1.0, 1.06, 1.0, 1.0])
    assert times(AWAY) == pytest.approx([1.2, 0.9, 1.0, 1.06, 1.0, 1.0])


def test_each_quarter_has_its_pace_and_the_fourth_goes_by_the_margin() -> None:
    given = read(clock_milk=1.1)
    # The first three quarters whatever the margin, and the start of the fourth with every wide margin in
    # the band at its end. An overtime is all last five minutes.
    period = np.array([1, 2, 3, 3, 4, 4, 4, 4, 5])
    margins = np.array([0, 9, -9, 9, -30, 0, 9, 30, 9])
    left = np.array([600.0, 600.0, 600.0, 20.0, 600.0, 600.0, 600.0, 600.0, 200.0])
    times = late_game.pace(given, period, np.repeat(AWAY, 9), margins, left)
    assert times.tolist() == pytest.approx([0.97, 0.98, 0.99, 1.0, 1.02, 1.04, 1.06, 1.06, 1.2])


def test_a_margin_past_the_last_is_in_the_fourth_quarters_widest_band() -> None:
    given = replace(
        read(), fourth_margins=np.array([(-20, -20), (-19, -1), (0, 0), (1, 19), (20, 20)]),
        fourth_pace=np.array([0.95, 1.0, 1.01, 1.08, 1.03]),
    )  # fmt: skip
    margins = np.array([-41, -20, -19, 0, 19, 20, 35])
    times = late_game.pace(given, 4, np.repeat(HOME, 7), margins, np.full(7, 600.0))
    assert times.tolist() == pytest.approx([0.95, 0.95, 1.0, 1.01, 1.08, 1.03, 1.03])


def test_a_coachs_ratios_are_used_as_far_as_their_weight_goes() -> None:
    ratios = [Value("E7", f"{name}_ratio", team_id=NUGGETS, number=1.4) for name in
              ("intentional_foul", "clock_milk", "two_for_one")]  # fmt: skip
    for weight, ratio in ((0.0, 1.0), (0.5, 1.2), (1.0, 1.4)):
        given = context(*ratios, Value("E7", "coach_weight", number=weight))
        found = late_game.late_game_of(given, TEAMS)
        assert found is not None
        for one in (found.fouls, found.milk, found.twos):
            assert one.tolist() == pytest.approx([ratio, 1.0])
        # A backtest scores them whole, whatever the registry has.
        whole = late_game.late_game_of(given, TEAMS, coach_weight=1.0)
        assert whole is not None and whole.milk.tolist() == pytest.approx([1.4, 1.0])


def test_a_possession_may_go_for_two_by_the_seconds_left_and_the_coach() -> None:
    given = read(two_for_one=1.5)
    left = np.array([27.9, 28.0, 38.0, 47.9, 48.0])
    assert late_game.may_go_for_two(given, left).tolist() == [False, True, True, True, False]
    assert late_game.goes_for_two(given, HOME, np.array([38.0])) == pytest.approx([0.9])
    assert late_game.goes_for_two(given, AWAY, np.array([38.0])) == pytest.approx([0.6])


@pytest.mark.parametrize("share", [0.1, 0.5, 0.9])
def test_the_lengths_are_aimed_at_a_share(share: float) -> None:
    drawn = (np.arange(10_000) + 0.5) / 10_000
    moved = late_game.aimed(drawn, np.full(drawn.size, 0.3), np.full(drawn.size, share))
    assert (moved <= 0.3).mean() == pytest.approx(share, abs=1e-3)
    assert moved.min() >= 0 and moved.max() <= 1 and (np.diff(moved) > 0).all()
    # On either side the numbers are spread as evenly as they were.
    for side in (moved[moved <= 0.3] / 0.3, (moved[moved > 0.3] - 0.3) / 0.7):
        assert side.mean() == pytest.approx(0.5, abs=1e-3) and side.std() == pytest.approx(12**-0.5, abs=1e-3)
    for sure in (0.0, 1.0):
        assert np.array_equal(
            late_game.aimed(drawn, np.full(drawn.size, sure), np.full(drawn.size, share)), drawn
        )
