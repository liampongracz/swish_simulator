"""The penalty: how a defense fouls, and what its fouls give, by where it stands."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, tables
from swish.features import penalty as features
from swish.features.penalty import penalty_table
from swish.models import penalty
from tests.features.helpers import context_of, eastern
from tests.models.test_baseline import GAME

# Rows as the feature reads them: overtime, late, the fouls and the late fouls before the chance, the
# builder's mark, and then the chances, their fouls, their trips to the line and the free throws.
ROWS = [
    (False, False, 0, 0, None, 4000, 200, 2, 4),
    (False, False, 3, 0, None, 3000, 210, 6, 12),
    (False, False, 5, 0, None, 2000, 200, 199, 398),
    (False, True, 2, 0, None, 500, 60, 24, 48),
    (False, True, 4, 1, None, 500, 130, 130, 260),
    (True, False, 1, 0, None, 100, 5, 0, 0),
]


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
    for overtime in (False, True):
        for left in (720.0, 120.1, 120.0, 0.0):
            found = penalty.to_give(given, overtime, np.full(fouls.size, left), fouls, late)
            expected = [
                features.to_give(overtime, left <= 120, int(one), int(other))
                for one, other in zip(fouls, late, strict=True)
            ]
            assert found.tolist() == expected
    # The fifth foul of a quarter, the fourth of an overtime and the second of the last two minutes
    # are the ones that give free throws.
    one = np.array([300.0])
    assert [penalty.to_give(given, False, one, np.array([n]), np.array([0]))[0] for n in (3, 4)] == [1, 0]
    assert [penalty.to_give(given, True, one, np.array([n]), np.array([0]))[0] for n in (2, 3)] == [1, 0]
    end, two = np.array([60.0]), np.array([2])
    assert [penalty.to_give(given, False, end, two, np.array([n]))[0] for n in (0, 1)] == [1, 0]


def test_a_standing_moves_the_fouls_by_its_rate_over_the_leagues() -> None:
    given = standings()
    overall = 805 / 10_100
    give, left = np.array([4, 1, 0]), np.full(3, 400.0)
    found = penalty.more_fouls(given, False, left, give)
    assert np.exp(found) == pytest.approx(np.array([0.05, 0.07, 0.10]) / overall, rel=1e-3)
    # The league's chances, each moved by its own standing, foul as often as the league does.
    chances = np.array([row[5] for row in ROWS], dtype=float)
    moved = [
        np.exp(penalty.more_fouls(given, row[0], np.array([60.0 if row[1] else 400.0]), np.array([to])))[0]
        for row, to in zip(ROWS, (4, 1, 0, 1, 0, 2), strict=True)
    ]
    assert (chances * moved).sum() / chances.sum() == pytest.approx(1.0, abs=1e-3)
    # A standing the league never had takes its side's rate.
    assert penalty.more_fouls(given, True, np.array([60.0]), np.array([0])) == pytest.approx(
        np.log(330 / 2500 / overall), abs=1e-3
    )


def test_a_foul_sends_them_to_the_line_in_the_penalty_and_seldom_out_of_it() -> None:
    given = standings()
    line = penalty.to_the_line(given, False, np.full(3, 400.0), np.array([4, 1, 0]))
    side = 32 / 475
    assert line == pytest.approx(
        [(2 + 50 * side) / 250, (6 + 50 * side) / 260, (199 + 50 * 329 / 330) / 250], abs=1e-4
    )
    assert line[0] < line[1] < 0.05 < 0.99 < line[2] <= 1


def test_fouls_on_purpose_drawn_apart_leave_the_last_two_minutes_the_rest_of_a_periods_rates() -> None:
    given = standings()
    give, left = np.array([1, 0, 1, 0]), np.array([60.0, 60.0, 400.0, 400.0])
    overall = 805 / 10_100
    moved = np.exp(penalty.more_fouls(given, False, left, give, apart=True)) * overall
    # The first two are what they would be with more than two minutes left, over every standing out of
    # the penalty and in it, and the others their own standing's as before.
    assert moved == pytest.approx([415 / 7100, 200 / 2000, 210 / 3000, 200 / 2000], rel=1e-3)
    late = np.exp(penalty.more_fouls(given, False, left, give)) * overall
    assert late == pytest.approx([60 / 500, 130 / 500, 210 / 3000, 200 / 2000], rel=1e-3)
    line = penalty.to_the_line(given, False, left, give, apart=True)
    side = 32 / 475
    assert line[0] == pytest.approx((8 + 50 * side) / 465, abs=1e-4) and line[1] > 0.99
    assert penalty.to_the_line(given, False, left, give)[0] == pytest.approx((24 + 50 * side) / 110, abs=1e-4)


def test_a_context_without_the_penalty_has_none() -> None:
    assert penalty.standings_of(context()) is None
