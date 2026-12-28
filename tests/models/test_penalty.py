"""The penalty: how a defense fouls, and what its fouls give, by where it stands."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, tables
from swish.features import penalty as features
from swish.features.penalty import StretchCell, penalty_table
from swish.models import penalty
from tests.features.helpers import context_of, eastern
from tests.models.test_baseline import GAME

# Rows as the feature reads them: overtime, late, one of the first three quarters, the fouls and the late
# fouls before the chance, the builder's mark, and then the chances, their fouls, their trips to the line
# and the free throws.
ROWS = [
    (False, False, True, 0, 0, None, 4000, 200, 2, 4),
    (False, False, False, 3, 0, None, 3000, 210, 6, 12),
    (False, False, True, 5, 0, None, 2000, 200, 199, 398),
    (False, True, True, 2, 0, None, 200, 8, 1, 2),
    (False, True, False, 2, 0, None, 300, 52, 23, 46),
    (False, True, True, 4, 1, None, 200, 12, 12, 24),
    (False, True, False, 4, 1, None, 300, 118, 118, 236),
    (True, False, False, 1, 0, None, 100, 5, 0, 0),
]
# The fouls to give in each, and a period it could be of.
GIVE = (4, 1, 0, 1, 1, 0, 0, 2)
PERIODS = (1, 4, 1, 1, 4, 1, 4, 5)


def standings() -> penalty.Standings:
    table = penalty_table(ROWS, 0.0)
    assert table is not None
    found = penalty.standings_of(context(table))
    assert found is not None
    return found


def context(*laid: features.Penalty) -> Context:
    found = context_of(GAME, eastern(GAME.game_date, 17), (), stage=3)
    return replace(found, tables=tuple(tables.given("H3", one) for one in laid))


def test_the_fouls_to_give_are_the_features_for_every_count() -> None:
    given = standings()
    fouls, late = (grid.ravel() for grid in np.meshgrid(np.arange(8), np.arange(4)))
    for period in (1, 4, 5, 6):
        for left in (720.0, 120.1, 120.0, 0.0):
            found = penalty.to_give(given, period, np.full(fouls.size, left), fouls, late)
            expected = [
                features.to_give(period > 4, left <= 120, int(one), int(other))
                for one, other in zip(fouls, late, strict=True)
            ]
            assert found.tolist() == expected
    # The fifth foul of a quarter, the fourth of an overtime and the second of the last two minutes
    # are the ones that give free throws.
    one = np.array([300.0])
    assert [penalty.to_give(given, 4, one, np.array([n]), np.array([0]))[0] for n in (3, 4)] == [1, 0]
    assert [penalty.to_give(given, 5, one, np.array([n]), np.array([0]))[0] for n in (2, 3)] == [1, 0]
    end, two = np.array([60.0]), np.array([2])
    assert [penalty.to_give(given, 4, end, two, np.array([n]))[0] for n in (0, 1)] == [1, 0]


def test_a_standing_moves_the_fouls_by_its_rate_over_the_leagues() -> None:
    given = standings()
    overall = 805 / 10_100
    give, left = np.array([4, 1, 0]), np.full(3, 400.0)
    found = penalty.more_fouls(given, 1, left, give)
    assert np.exp(found) == pytest.approx(np.array([0.05, 0.07, 0.10]) / overall, rel=1e-3)
    # The league's chances, each moved by its own standing, foul as often as the league does.
    chances = np.array([row[6] for row in ROWS], dtype=float)
    moved = [
        np.exp(penalty.more_fouls(given, period, np.array([60.0 if row[1] else 400.0]), np.array([to])))[0]
        for row, period, to in zip(ROWS, PERIODS, GIVE, strict=True)
    ]
    assert (chances * moved).sum() / chances.sum() == pytest.approx(1.0, abs=1e-3)
    # A standing the league never had takes its side's rate.
    assert penalty.more_fouls(given, 5, np.array([60.0]), np.array([0])) == pytest.approx(
        np.log(330 / 2500 / overall), abs=1e-3
    )


def test_a_foul_sends_them_to_the_line_in_the_penalty_and_seldom_out_of_it() -> None:
    given = standings()
    line = penalty.to_the_line(given, 1, np.full(3, 400.0), np.array([4, 1, 0]))
    side = 32 / 475
    assert line == pytest.approx(
        [(2 + 50 * side) / 250, (6 + 50 * side) / 260, (199 + 50 * 329 / 330) / 250], abs=1e-4
    )
    assert line[0] < line[1] < 0.05 < 0.99 < line[2] <= 1


def test_fouls_on_purpose_drawn_apart_leave_a_games_last_two_minutes_the_rest_of_a_periods_rates() -> None:
    given = standings()
    give, left = np.array([1, 0, 1, 0]), np.array([60.0, 60.0, 400.0, 400.0])
    overall = 805 / 10_100
    moved = np.exp(penalty.more_fouls(given, 4, left, give, apart=True)) * overall
    # The first two are what they would be with more than two minutes left, over every standing out of
    # the penalty and in it, and the others their own standing's as before.
    assert moved == pytest.approx([415 / 7100, 200 / 2000, 210 / 3000, 200 / 2000], rel=1e-3)
    late = np.exp(penalty.more_fouls(given, 4, left, give)) * overall
    assert late == pytest.approx([60 / 500, 130 / 500, 210 / 3000, 200 / 2000], rel=1e-3)
    line = penalty.to_the_line(given, 4, left, give, apart=True)
    side = 32 / 475
    assert line[0] == pytest.approx((8 + 50 * side) / 465, abs=1e-4) and line[1] > 0.99
    assert penalty.to_the_line(given, 4, left, give)[0] == pytest.approx((24 + 50 * side) / 110, abs=1e-4)


def test_the_first_three_quarters_last_two_minutes_have_rates_of_their_own_with_those_fouls_apart() -> None:
    given = standings()
    give, left = np.array([1, 0, 1, 0]), np.array([60.0, 60.0, 400.0, 400.0])
    overall, side = 805 / 10_100, 32 / 475
    for period in (1, 3):
        moved = np.exp(penalty.more_fouls(given, period, left, give, apart=True)) * overall
        assert moved == pytest.approx([8 / 200, 12 / 200, 210 / 3000, 200 / 2000], rel=1e-3)
        line = penalty.to_the_line(given, period, left, give, apart=True)
        assert line[0] == pytest.approx((1 + 50 * side) / 58, abs=1e-4) and line[1] > 0.99
        # With them in, every quarter's last two minutes are together.
        together = np.exp(penalty.more_fouls(given, period, left, give)) * overall
        assert together[:2] == pytest.approx([60 / 500, 130 / 500], rel=1e-3)


def test_the_clock_moves_a_foul_by_the_four_minutes_it_comes_in() -> None:
    table = penalty_table(ROWS, 0.0)
    assert table is not None
    by_clock = {
        (1, 0): StretchCell(100, 5, 10.0, 200, 8, 16.0, -0.7, -0.6),
        (4, 2): StretchCell(100, 12, 10.0, 200, 18, 16.0, 0.2, 0.1),
        (5, 0): StretchCell(100, 11, 10.0, 200, 17, 16.0, 0.3, 0.4),
    }
    given = penalty.standings_of(context(replace(table, by_clock=by_clock)))
    assert given is not None
    left = np.array([720.0, 480.1, 480.0, 240.0, 0.0])
    assert penalty.stretch_of(1, left).tolist() == [0, 0, 1, 2, 2]
    assert penalty.more_shooting(given, 1, left).tolist() == [-0.7, -0.7, 0, 0, 0]
    assert penalty.more_shooting(given, 4, left).tolist() == [0, 0, 0, 0.2, 0.2]
    # An overtime is one stretch, and every one after the first is the same.
    assert penalty.more_shooting(given, 5, left[2:]).tolist() == [0.3] * 3
    assert penalty.more_shooting(given, 7, left[2:]).tolist() == [0.3] * 3
    # A foul not on a shot has the clock's with its standing's, but in a period's last two minutes.
    late, give = np.array([240.0, 120.1, 120.0]), np.full(3, 1)
    for period, more in ((4, [0.1, 0.1, 0.0]), (2, [0.0, 0.0, 0.0]), (6, [0.4, 0.4, 0.0])):
        alone = penalty.more_fouls(standings(), period, late, give)
        assert penalty.more_fouls(given, period, late, give) - alone == pytest.approx(more), period
    assert penalty.more_fouls(given, 1, left[:1], np.array([4])) == pytest.approx(
        penalty.more_fouls(standings(), 1, left[:1], np.array([4])) - 0.6
    )


def test_a_context_without_the_penalty_has_none() -> None:
    assert penalty.standings_of(context()) is None
