"""The stage 2 gate: stage 2 against stage 1 on the misses, the ranges, the margins and totals, and
the double-doubles and triple-doubles."""

from datetime import date, timedelta

from swish.backtest.gate import GateRows, add_game, gate_of, reached
from swish.models import PlayerLine
from swish.pricer.milestones import Milestone

DAY = date(2024, 11, 1)
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")


def line(minutes: float, points: float) -> PlayerLine:
    counts = dict.fromkeys(STATS, 1.0) | {"points": points}
    return PlayerLine(10, 1, minutes, counts, 1.0)


def test_a_double_double_is_two_categories_of_ten() -> None:
    assert reached([10, 10, 2, None, 0]) == 2
    assert reached([9, 30, 10, 10, 1]) == 3


def test_stage_2_nearer_what_happened_passes_and_a_range_far_off_fails() -> None:
    rows = GateRows()
    for at in range(40):
        day = DAY + timedelta(days=at)
        # The player plays 30 minutes and scores 20 with 10 rebounds. Stage 1 said 24 and 12, and 1
        # rebound, stage 2 said 29 and 19, and none, and gives him a double-double three times in
        # five.
        averages = {(10, 1): (29.0, dict.fromkeys(STATS, 1.0) | {"points": 19.0, "rebounds": 0.0})}
        chances = [Milestone(10, 1, 0.6, 0.01, 100)]
        results = [("g", 10, 1, 1800, 20, 10, 1, 1, 1, 1, 1)]
        add_game(
            rows, day, [line(24.0, 12.0)], averages, chances, results, (5.0, 220.0, 4.0, 221.0, 2.0, 215.0)
        )
    coverage = {"minutes": (20, 32, 40), "points": (10, 32, 40)}
    gate = gate_of(rows, coverage)
    shown = {verdict.what: verdict for verdict in gate.verdicts}
    assert shown["minutes: no worse than stage 1"].passed is True
    assert shown["points: no worse than stage 1"].passed is True
    assert shown["rebounds: no worse than stage 1"].passed is False
    assert shown["minutes: ranges"].passed is True
    assert shown["points: ranges"].passed is False
    assert shown["margin: no worse than stage 1"].passed is True
    assert shown["prop log loss against the closing line"].passed is None
    assert not gate.passed
    # He reached a double-double every game: stage 2's 0.6 beats a reference that starts from the
    # league's rate and learns his.
    doubles = gate.milestones["double_double"]
    assert doubles.rows == 40 and doubles.compared is not None
    assert doubles.bands == ((0.5, 40, 0.6, 1.0),)


def test_an_average_a_little_worse_than_stage_1s_is_no_worse() -> None:
    def gate_with(rebounds: float) -> bool | None:
        rows = GateRows()
        for at in range(40):
            day = DAY + timedelta(days=at)
            # He gets 10 rebounds a game. Stage 1 said 9, a miss of 1; stage 2 one more or less a
            # game by turns around the line it is given, so a little worse, steadily.
            given = rebounds + (0.02 if at % 2 else -0.02)
            averages = {(10, 1): (30.0, dict.fromkeys(STATS, 1.0) | {"points": 20.0, "rebounds": given})}
            results = [("g", 10, 1, 1800, 20, 10, 1, 1, 1, 1, 1)]
            stage_1 = PlayerLine(
                10, 1, 30.0, dict.fromkeys(STATS, 1.0) | {"points": 20.0, "rebounds": 9.0}, 1.0
            )
            add_game(rows, day, [stage_1], averages, [], results, (5.0, 220.0, 4.0, 221.0, 2.0, 215.0))
        verdicts = {verdict.what: verdict for verdict in gate_of(rows, {}).verdicts}
        return verdicts["rebounds: no worse than stage 1"].passed

    # Worse by half a percent of stage 1's miss passes; by 5 percent fails.
    assert gate_with(8.995) is True
    assert gate_with(8.95) is False
