"""The stage 2 gate: stage 2 against stage 1 on the misses, the CRPS, the ranges, the margins and
totals, the props at the closing line, and the double-doubles and triple-doubles; and the market
weight test."""

import math
from datetime import date, timedelta

import numpy as np
import pytest

from swish.backtest.gate import (
    AGAINST_STAGE_1,
    FAILED,
    INCOMPLETE,
    PASSED,
    STAGE_1_CLOSE,
    STAGE_2_CLOSE,
    Gate,
    GateRows,
    Verdict,
    add_closing,
    add_game,
    gate_of,
    learn,
    reached,
    real_lines,
    weighed,
)
from swish.backtest.market import Closing
from swish.backtest.scoring import crps
from swish.models import PlayerLine
from swish.pricer.milestones import Milestone
from swish.pricer.settle import Market, Shares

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
    assert shown["props: log loss no worse than stage 1"].passed is None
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


POINTS = Market("player_points", "player", "full_game", "points", "player_over_under", "props_standard")
COMBINED = Market(
    "player_points_rebounds", "player", "full_game", "points_rebounds", "player_over_under", "props_standard"
)
FIELD_GOALS = Market(
    "player_field_goals", "player", "full_game", "field_goals_made", "player_over_under", "props_standard"
)
DOUBLES = Market(
    "player_double_double", "player", "full_game", "double_double", "player_yes_no", "props_standard"
)
MONEYLINE = Market("h2h", "game", "full_game", "margin", "moneyline", "game_lines")
SPREAD = Market("spreads", "game", "full_game", "margin", "spread", "game_lines")


class Says:
    """A model that gives every side it is asked of the same chance, out of 1,000 games, and prices
    none of the statistics it is told it doesn't have."""

    def __init__(self, chance: float | None, without: tuple[str, ...] = ()) -> None:
        self.chance, self.without = chance, without

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        if self.chance is None or market.stat_name in self.without:
            return None
        wins = round(1000 * self.chance)
        return Shares(wins, 0, 1000 - wins)


def test_a_players_real_line_has_the_sums_and_the_milestones_and_leaves_out_what_isnt_known() -> None:
    lines = real_lines([("g", 10, 1, 1800, 20, 10, 3, 2, 1, 0, 4), ("g", 10, 2, 600, 8, None, 1, 0, 0, 0, 1)])
    assert lines[1]["points_rebounds_assists"] == 33 and lines[1]["blocks_steals"] == 1
    assert lines[1]["threes_made"] == 2 and lines[1]["double_double"] == 1 and lines[1]["triple_double"] == 0
    # No rebounds known: no sum with them, and no milestone.
    assert (
        "rebounds" not in lines[2] and "points_rebounds" not in lines[2] and "double_double" not in lines[2]
    )
    assert lines[2]["points_assists"] == 9


def test_props_at_the_close_are_scored_against_stage_1_and_the_closing_line() -> None:
    rows = GateRows()
    for at in range(40):
        day = DAY + timedelta(days=at)
        # He scores 20 with 10 rebounds, over 19.5 points. Stage 2 gave the over 70%, stage 1 55%, the
        # close 50%. His 30 points and rebounds pushed; the double-double only stage 2 prices.
        players = real_lines([("g", 10, 1, 1800, 20, 10, 3, 2, 1, 0, 4)])
        closing = [
            Closing(POINTS, 1, "over", 19.5, 0.5),
            Closing(COMBINED, 1, "over", 30.0, 0.5),
            Closing(DOUBLES, 1, "yes", None, 0.3),
            # Nothing of his field goals is known, and the second player didn't play.
            Closing(FIELD_GOALS, 1, "over", 7.5, 0.5),
            Closing(POINTS, 2, "over", 9.5, 0.5),
            # The home team won by 5, a favorite of 3.5 at the close.
            Closing(MONEYLINE, None, "home", None, 0.6),
            Closing(SPREAD, None, "home", -3.5, 0.5),
        ]
        stage_1 = Says(0.55, without=("double_double",))
        add_closing(rows, day, closing, Says(0.7), stage_1, players, (5.0, 220.0))
    assert rows.pushes == {"player_points_rebounds": 40}
    assert set(rows.markets) == {"player_points", "player_double_double", "h2h", "spreads"}
    assert rows.markets["h2h"][0] == (DAY, 0.7, 0.6, True)
    assert rows.markets["player_double_double"][0] == (DAY, 0.7, 0.3, True)
    # Only the points were priced by both stages.
    gate = gate_of(rows, {})
    compared = rows.props[AGAINST_STAGE_1].compared()
    assert compared is not None and compared.rows == 40
    assert compared.new == pytest.approx(-math.log(0.7)) and compared.old == pytest.approx(-math.log(0.55))
    shown = {verdict.what: verdict for verdict in gate.verdicts}
    assert shown["props: log loss no worse than stage 1"].passed is True
    assert gate.closing[STAGE_2_CLOSE].old == pytest.approx(math.log(2))
    assert gate.closing[STAGE_1_CLOSE].difference == pytest.approx(-math.log(0.55) - math.log(2))
    assert set(gate.weights) == {"player_points", "player_double_double", "h2h", "spreads"}
    assert gate.weights["player_points"].rows == 40 and gate.weights["player_points"].model_loss < math.log(2)


class Counted:
    """A stage that counts a side won in some of a number of simulated games."""

    def __init__(self, wins: int, games: int) -> None:
        self.wins, self.games = wins, games

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        return Shares(self.wins, 0, self.games - self.wins)


def test_a_side_none_of_the_simulated_games_won_is_held_half_a_game_off_zero() -> None:
    rows = GateRows()
    players = real_lines([("g", 10, 1, 1800, 20, 10, 3, 2, 1, 0, 4)])
    # None of a hundred games had him over 19.5, and he scored 20.
    add_closing(
        rows, DAY, [Closing(POINTS, 1, "over", 19.5, 0.5)], Counted(0, 100), Counted(0, 100), players, None
    )
    assert rows.markets["player_points"][0][1] == pytest.approx(0.005)


def test_without_stage_1_or_the_close_the_props_arent_scored_against_stage_1() -> None:
    rows = GateRows()
    players = real_lines([("g", 10, 1, 1800, 20, 10, 3, 2, 1, 0, 4)])
    add_closing(rows, DAY, [Closing(POINTS, 1, "over", 19.5, 0.5)], Says(0.7), None, players, None)
    add_closing(rows, DAY, [Closing(POINTS, 1, "over", 19.5, 0.5)], Says(None), Says(0.6), players, None)
    assert not rows.props and len(rows.markets["player_points"]) == 1
    shown = {verdict.what: verdict for verdict in gate_of(rows, {}).verdicts}
    assert shown["props: log loss no worse than stage 1"].passed is None


def test_the_market_weight_test_finds_a_model_that_knows_more_and_one_that_doesnt() -> None:
    random = np.random.default_rng(7)
    days = [DAY + timedelta(days=at) for at in range(100) for _ in range(40)]
    truth = random.uniform(0.2, 0.8, len(days))
    won = random.random(len(days)) < truth
    # The market knows the truth only roughly; one model knows it, the other is noise.
    blur = 1 / (1 + np.exp(-(np.log(truth / (1 - truth)) + random.normal(0, 0.8, len(days)))))
    noise = random.uniform(0.2, 0.8, len(days))
    knows = weighed(list(zip(days, truth, blur, won, strict=True)), pushes=3)
    guesses = weighed(list(zip(days, noise, blur, won, strict=True)))
    assert knows is not None and guesses is not None
    assert knows.rows == 4000 and knows.pushes == 3
    assert knows.knows_more and knows.low > 0.5 and knows.blend > 0.5
    assert knows.model_loss < knows.market_loss
    assert not guesses.knows_more and guesses.low < 0 < guesses.high
    # Against a market that knows the truth, the noise gets next to no share of the blend.
    beaten = weighed(list(zip(days, noise, truth, won, strict=True)))
    assert beaten is not None and not beaten.knows_more and beaten.blend < 0.1
    assert weighed([]) is None


def test_a_thin_close_is_scored_for_stage_2_against_stage_1_and_left_out_of_the_market_comparisons() -> None:
    rows = GateRows()
    players = real_lines([("g", 10, 1, 1800, 20, 10, 3, 2, 1, 0, 4)])
    # One shaded book at the close.
    closing = [Closing(POINTS, 1, "over", 19.5, 0.35, is_thin=True)]
    add_closing(rows, DAY, closing, Says(0.7), Says(0.55), players, None)
    assert rows.thin == {"player_points": 1} and not rows.markets
    assert set(rows.props) == {AGAINST_STAGE_1}
    gate = gate_of(rows, {})
    assert gate.thin == {"player_points": 1} and not gate.weights and not gate.closing
