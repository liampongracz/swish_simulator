"""The shared arithmetic: worked examples that match by hand, and planted rates that are recovered."""

import math
import random

import pytest

from swish.features import FeatureError
from swish.features.arithmetic import (
    NOTHING,
    Estimate,
    Tally,
    games_ago,
    is_garbage_time,
    layered,
    recency_weights,
    shrink,
    spread,
    tally,
)

# Worked examples.


def test_a_game_is_as_old_as_the_games_played_since() -> None:
    assert games_ago([2025, 2025, 2025], 2025) == [2, 1, 0]
    assert games_ago([], 2025) == []


def test_an_offseason_between_a_game_and_tonight_counts_as_extra_games() -> None:
    # Two games of last season and two of this one, with a summer worth 10 games.
    assert games_ago([2024, 2024, 2025, 2025], 2025, 10) == [13, 12, 1, 0]
    # On opening night of the next season every game is a summer older, and last season's two.
    assert games_ago([2024, 2024, 2025, 2025], 2026, 10) == [23, 22, 11, 10]
    # A season missed whole has its summer too.
    assert games_ago([2023], 2025, 10) == [20]


def test_games_out_of_order_or_from_the_future_are_refused() -> None:
    with pytest.raises(FeatureError, match="aren't oldest first"):
        games_ago([2025, 2024], 2025)
    with pytest.raises(FeatureError, match="reads only games before"):
        games_ago([2025, 2026], 2025)


def test_a_games_weight_halves_every_half_life() -> None:
    assert recency_weights([0, 8, 16, 4], 8) == [1.0, 0.5, 0.25, 0.5**0.5]
    assert recency_weights([0, 8, 160], None) == [1.0, 1.0, 1.0]
    with pytest.raises(FeatureError, match="A half-life of 0 games isn't one"):
        recency_weights([0], 0)
    with pytest.raises(FeatureError, match="an age below 0"):
        recency_weights([-1], 8)


def test_a_tally_adds_each_game_up_under_its_weight() -> None:
    # 3 of 10 a game ago at half weight, and 5 of 10 last night.
    counted = tally([3, 5], [10, 10], [0.5, 1.0])
    assert counted == Tally(successes=6.5, opportunities=15.0, squares=12.5)
    assert counted.rate == 6.5 / 15
    # Fifteen weighted attempts, unevenly weighted, say as much as 18 counted evenly.
    assert counted.sample == 18.0
    # With every weight 1 the sample is the attempts themselves.
    assert tally([3, 5], [10, 10]).sample == 20.0
    assert NOTHING.rate is None and NOTHING.sample == 0.0
    assert tally([], []) == NOTHING


def test_a_tally_takes_one_of_each_for_each_game_and_nothing_below_zero() -> None:
    with pytest.raises(FeatureError, match="2 successes, 1 opportunities and 2 weights"):
        tally([1, 2], [3], [1, 1])
    with pytest.raises(FeatureError, match="below 0"):
        tally([1], [-3])
    with pytest.raises(FeatureError, match="below 0"):
        tally([1], [3], [-0.5])


def test_shrinking_is_the_designs_formula() -> None:
    # (6.5 + 5 x 0.4) / (15 + 5) = 0.425, on a sample of 20 squared over 12.5 + 5.
    assert shrink(tally([3, 5], [10, 10], [0.5, 1.0]), 0.4, 5) == Estimate(0.425, 400 / 17.5)
    # With every weight 1, the sample is the opportunities and k together.
    assert shrink(tally([8], [20]), 0.4, 5) == Estimate(10 / 25, 25.0)


def test_at_k_opportunities_the_estimate_is_half_the_players_own_rate_and_half_the_prior() -> None:
    estimate = shrink(tally([90], [200]), 0.35, 200)
    assert estimate is not None
    assert estimate.rate == pytest.approx((0.45 + 0.35) / 2, abs=1e-15)


def test_with_nothing_counted_the_estimate_is_the_prior_on_a_sample_of_k() -> None:
    assert shrink(NOTHING, 0.36, 150) == Estimate(0.36, 150.0)


def test_with_no_prior_the_estimate_is_the_tallys_own_rate_or_missing() -> None:
    assert shrink(tally([8], [20]), None, 5) == Estimate(0.4, 20.0)
    assert shrink(tally([8], [20]), 0.9, 0) == Estimate(0.4, 20.0)
    assert shrink(NOTHING, None, 5) is None
    assert shrink(NOTHING, 0.4, 0) is None
    with pytest.raises(FeatureError, match="A k of -1 isn't one"):
        shrink(NOTHING, 0.4, -1)


def test_layers_shrink_one_into_the_next() -> None:
    # A league rate of 0.35. Last season 400 of 1,000, and this season 30 of 60, each with a k of 200.
    last_season = (400 + 200 * 0.35) / 1200
    assert last_season == pytest.approx(0.3916666666666667, abs=1e-15)
    estimate = layered(0.35, [(tally([400], [1000]), 200), (tally([30], [60]), 200)])
    assert estimate is not None
    assert estimate == Estimate((30 + 200 * last_season) / 260, 260.0)
    assert estimate.rate == pytest.approx(0.4166666666666667, abs=1e-15)


def test_a_rookie_leans_on_the_first_layer_and_has_the_widest_range() -> None:
    rookie = layered(0.33, [(NOTHING, 200), (tally([4], [10]), 200)])
    veteran = layered(0.33, [(tally([400], [1000]), 200), (tally([200], [500]), 200)])
    assert rookie is not None and veteran is not None
    # Ten attempts barely move him from the league's rate.
    assert rookie.rate == pytest.approx((4 + 200 * 0.33) / 210)
    assert rookie.sample == 210.0
    assert veteran.sample == 700.0


def test_layers_with_nothing_to_give_are_passed_over() -> None:
    # No league prior and no last season: this season's own rate.
    assert layered(None, [(NOTHING, 200), (tally([30], [60]), 200)]) == Estimate(0.5, 60.0)
    assert layered(None, [(NOTHING, 200), (NOTHING, 200)]) is None
    # A last layer with nothing in it and no k leaves the estimate of the layer before.
    assert layered(0.35, [(tally([40], [100]), 100), (NOTHING, 0)]) == Estimate(0.375, 200.0)
    with pytest.raises(FeatureError, match="no layer"):
        layered(0.35, [])


def test_the_spread_is_the_weighted_standard_deviation() -> None:
    # 30, 34 and 38 minutes: a mean of 34, and squares of 16, 0 and 16 over two games' freedom.
    assert spread([30, 34, 38]) == 4.0
    # With weights 1, 1 and 2 the mean is 35. The squares come to 25 + 1 + 2 x 9 = 44, over
    # 4 less 6/4 of weight.
    assert spread([30, 34, 38], [1, 1, 2]) == pytest.approx(math.sqrt(44 / 2.5), abs=1e-15)
    assert spread([30]) is None
    assert spread([]) is None
    # One game has no spread whatever its weight. These two weights round to leave a little
    # freedom, and gave a spread of 0.0 and of 3e-07 before the review.
    assert spread([25.0], [0.18728838460958522]) is None
    assert spread([25.0], [6.353649100015468]) is None
    # A game of no weight is no game.
    assert spread([25.0, 31.0], [0.4, 0.0]) is None
    with pytest.raises(FeatureError, match="2 values and 1 weights"):
        spread([1, 2], [1])


def test_garbage_time_is_a_margin_of_20_with_under_8_minutes_left() -> None:
    eight_left = 40 * 60
    assert is_garbage_time(eight_left + 1, 20)
    assert is_garbage_time(eight_left + 1, -27)
    # Exactly 8 minutes left isn't under 8, and 19 points isn't 20.
    assert not is_garbage_time(eight_left, 20)
    assert not is_garbage_time(eight_left + 1, 19)
    assert not is_garbage_time(30 * 60, 35)
    # The rule's two numbers are tuned in backtests.
    assert is_garbage_time(37 * 60, 16, margin_at_least=15, seconds_left_under=12 * 60)


# Planted rates.


def made_up_games(rate_of: list[float], attempts: int, seed: int) -> tuple[list[int], list[int]]:
    """A game for each rate in turn: the makes in that many attempts by a player whose true rate it is."""
    draw = random.Random(seed)
    makes = [sum(draw.random() < rate for _ in range(attempts)) for rate in rate_of]
    return makes, [attempts] * len(rate_of)


def test_a_planted_rate_is_recovered_from_enough_games() -> None:
    makes, attempts = made_up_games([0.37] * 400, 8, seed=1)
    estimate = shrink(tally(makes, attempts), 0.30, 150)
    assert estimate is not None
    # 3,200 attempts put the estimate within two standard errors of the truth, prior and all.
    assert estimate.rate == pytest.approx(0.37, abs=2 * math.sqrt(0.37 * 0.63 / 3200))
    assert estimate.sample == 3350.0


def test_a_short_half_life_recovers_a_rate_that_changed_and_no_decay_averages_it() -> None:
    # A shooter at 30 percent for 150 games, then at 42 percent for 50.
    makes, attempts = made_up_games([0.30] * 150 + [0.42] * 50, 20, seed=2)
    ages = games_ago([2025] * 200, 2025)
    recent = shrink(tally(makes, attempts, recency_weights(ages, 10)), 0.33, 100)
    whole = shrink(tally(makes, attempts, recency_weights(ages, None)), 0.33, 100)
    assert recent is not None and whole is not None
    assert recent.rate == pytest.approx(0.42, abs=0.03)
    assert whole.rate == pytest.approx(0.33, abs=0.02)
    # The short half-life leans on few games, so its range is wider.
    assert recent.sample < whole.sample / 5


def test_few_games_stay_near_the_prior() -> None:
    makes, attempts = made_up_games([0.60] * 3, 5, seed=3)
    estimate = shrink(tally(makes, attempts), 0.35, 300)
    assert estimate is not None
    assert estimate.rate == pytest.approx(0.35, abs=0.02)


def test_the_order_the_games_come_in_changes_nothing() -> None:
    makes, attempts = made_up_games([0.31, 0.44] * 60, 13, seed=4)
    weights = recency_weights(games_ago([2025] * 120, 2025, 12), 7)
    games = list(zip(makes, attempts, weights, strict=True))
    first = shrink(tally(makes, attempts, weights), 1 / 3, 77)
    for seed in range(5):
        random.Random(seed).shuffle(games)
        again = shrink(tally(*(list(column) for column in zip(*games, strict=True))), 1 / 3, 77)
        assert again == first
