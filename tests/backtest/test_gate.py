"""The stage 2 gate: stage 2 against stage 1 on the misses, the CRPS, the ranges, the margins and
totals, and the double-doubles and triple-doubles."""

from datetime import date, timedelta

import numpy as np
import pytest

from swish.backtest.gate import (
    FAILED,
    INCOMPLETE,
    PASSED,
    Gate,
    GateRows,
    Verdict,
    add_game,
    gate_of,
    learn,
    reached,
)
from swish.backtest.scoring import crps
from swish.models import PlayerLine
from swish.pricer.milestones import Milestone

DAY = date(2024, 11, 1)
SEASON = 2024
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")


def line(minutes: float, points: float) -> PlayerLine:
    counts = dict.fromkeys(STATS, 1.0) | {"points": points}
    return PlayerLine(10, 1, minutes, counts, 1.0)


def test_a_double_double_is_two_categories_of_ten() -> None:
    assert reached([10, 10, 2, None, 0]) == 2
    assert reached([9, 30, 10, 10, 1]) == 3


def test_crps_is_the_absolute_miss_for_one_number_and_rewards_a_range_both_narrow_and_right() -> None:
    assert crps(np.array([7.0, 7.0, 7.0]), 10.0) == pytest.approx(3.0)
    # Half the games at 0 and half at 1, and 0 happened: the area between the two steps is a quarter.
    assert crps(np.array([0.0, 1.0]), 0.0) == pytest.approx(0.25)
    random = np.random.default_rng(1)
    near, wide, off = random.normal(0, 1, 4000), random.normal(0, 3, 4000), random.normal(2, 1, 4000)
    assert crps(near, 0.0) < crps(wide, 0.0) and crps(near, 0.0) < crps(off, 0.0)


def test_stage_2_nearer_what_happened_passes_and_a_range_far_off_fails() -> None:
    rows = GateRows()
    # The season before: a league in which one game in 20 was a double-double.
    for at in range(1000):
        learn(rows, SEASON - 1, 100 + at % 50, [20, 10 if at % 20 == 0 else 5, 2, 1, 1])
    for at in range(40):
        day = DAY + timedelta(days=at)
        # The player plays 30 minutes and scores 20 with 10 rebounds. Stage 1 said 24 and 12, and 1
        # rebound, stage 2 said 29 and 19, and none, and gives him a double-double three times in
        # five.
        averages = {(10, 1): (29.0, dict.fromkeys(STATS, 1.0) | {"points": 19.0, "rebounds": 0.0})}
        chances = [Milestone(10, 1, 0.6, 0.01, 100)]
        counts = (20, 10, 1, 1, 1, 1, 1)
        results = [("g", 10, 1, 1800, *counts)]
        # Stage 2's range of points is nearer than stage 1's, its margin's no worse.
        ranged = {"points": [(1.0, 3.0)], "margin": [(8.0, 8.0)], "total": [(10.0, 9.0)]}
        add_game(
            rows,
            day,
            SEASON,
            [line(24.0, 12.0)],
            averages,
            chances,
            results,
            (5.0, 220.0, 4.0, 221.0, 2.0, 215.0),
            ranged,
        )
        # The season check learns the day's games after it is scored.
        learn(rows, SEASON, 1, [counts[0], counts[1], counts[2], counts[4], counts[5]])
    coverage = {
        "minutes": (20, 32, 40),
        "points": (10, 32, 40),
        "margin": (20, 26, 40),
        "total": (20, 32, 40),
    }
    gate = gate_of(rows, coverage)
    shown = {verdict.what: verdict for verdict in gate.verdicts}
    assert shown["minutes: no worse than stage 1"].passed is True
    assert shown["points: no worse than stage 1"].passed is True
    assert shown["rebounds: no worse than stage 1"].passed is False
    assert shown["points: CRPS no worse than stage 1"].passed is True
    assert shown["rebounds: CRPS no worse than stage 1"].passed is None
    assert shown["minutes: ranges"].passed is True
    assert shown["points: ranges"].passed is False
    assert shown["margin: ranges"].passed is False
    assert shown["total: ranges"].passed is True
    assert shown["margin: no worse than stage 1"].passed is True
    assert shown["margin: CRPS no worse than stage 1"].passed is True
    assert shown["total: CRPS no worse than stage 1"].passed is False
    assert shown["prop log loss against the closing line"].passed is None
    assert gate.status == FAILED and not gate.passed
    # He reached a double-double every game. The reference starts from the league's rate the season
    # before, one in 20, and learns his: stage 2's 0.6 has the lower log loss over the 40 games.
    doubles = gate.milestones["double_double"]
    assert doubles.rows == 40 and doubles.compared is not None
    assert doubles.compared.difference < 0 and doubles.compared.wins > 0.5
    assert doubles.bands == ((0.5, 40, 0.6, 1.0),)


def test_a_gate_with_a_verdict_not_scored_is_incomplete_and_never_passed() -> None:
    passed, unscored, failed = Verdict("a", "", True), Verdict("b", "", None), Verdict("c", "", False)
    assert Gate((passed,), {}).status == PASSED and Gate((passed,), {}).passed
    assert Gate((passed, unscored), {}).status == INCOMPLETE and not Gate((passed, unscored), {}).passed
    assert Gate((failed, unscored), {}).status == FAILED


def test_the_reference_learns_every_game_before_the_day_and_none_of_the_days_own() -> None:
    def chances_given(learned: list[tuple[int, int, list[int]]]) -> list[float]:
        rows = GateRows()
        for season, player_id, counts in learned:
            learn(rows, season, player_id, counts)
        # Two players each reach a double-double on the day: neither's reference hears of the other's.
        played = [("g", 10, player_id, 1800, *(10,) * 7) for player_id in (2, 1)]
        chances = [Milestone(10, player_id, 0.5, 0.01, 100) for player_id in (2, 1)]
        add_game(rows, DAY, SEASON, [], {}, chances, played, None)
        return [one[2] for one in rows.milestones["double_double"]]

    double, single = [10, 10, 0, 0, 0], [10, 0, 0, 0, 0]
    # The season before, another player reached one in four games: the league's rate. This season,
    # before the day, he reached one in each of his ten: pulled toward the league's by ten games.
    before = [(SEASON - 1, 3, single)] * 3 + [(SEASON - 1, 3, double)]
    assert chances_given(before + [(SEASON, 1, double)] * 10) == pytest.approx([0.25, (10 + 2.5) / 20])
    # His own games of the season before count toward the league's rate and not toward his.
    assert chances_given([(SEASON - 1, 1, single)] * 3 + [(SEASON - 1, 1, double)]) == pytest.approx(
        [0.25, 0.25]
    )
    # Nothing learned, nothing known.
    assert chances_given([]) == [0.0, 0.0]


def test_an_average_a_little_worse_than_stage_1s_is_no_worse_and_one_shown_within_the_margin() -> None:
    def gate_with(rebounds: float, noise: float, days: int = 40) -> bool | None:
        rows = GateRows()
        for at in range(days):
            day = DAY + timedelta(days=at)
            # He gets 10 rebounds a game. Stage 1 said 9, a miss of 1; stage 2 a little more or less a
            # game by turns around the line it is given.
            given = rebounds + (noise if at % 2 else -noise)
            averages = {(10, 1): (30.0, dict.fromkeys(STATS, 1.0) | {"points": 20.0, "rebounds": given})}
            results = [("g", 10, 1, 1800, 20, 10, 1, 1, 1, 1, 1)]
            stage_1 = PlayerLine(
                10, 1, 30.0, dict.fromkeys(STATS, 1.0) | {"points": 20.0, "rebounds": 9.0}, 1.0
            )
            add_game(
                rows, day, SEASON, [stage_1], averages, [], results, (5.0, 220.0, 4.0, 221.0, 2.0, 215.0)
            )
        verdicts = {verdict.what: verdict for verdict in gate_of(rows, {}).verdicts}
        return verdicts["rebounds: no worse than stage 1"].passed

    # Worse by half a percent of stage 1's miss, steadily, passes; by 5 percent fails.
    assert gate_with(8.995, 0.005) is True
    assert gate_with(8.95, 0.005) is False
    # Worse by 1.5 percent, noisily: it can't be shown worse by more than the margin, and it can't be
    # shown within it, so it fails.
    assert gate_with(8.985, 0.02) is False
    # Half a percent worse but noisy over too few days to show it is within the margin fails too.
    assert gate_with(8.995, 0.02, days=10) is False
