"""The blend in log odds, the weight that fits the results, and the market weight test."""

import numpy as np
import pytest

from swish.pricer.blend import blend, fit_weight, log_loss, logit, weight_test


def test_the_blend_is_the_model_at_one_the_market_at_zero_and_between_them_otherwise() -> None:
    assert blend(0.6, 0.5, 1.0) == pytest.approx(0.6)
    assert blend(0.6, 0.5, 0.0) == pytest.approx(0.5)
    halfway = blend(0.6, 0.5, 0.5)
    assert 0.5 < halfway < 0.6
    assert logit(halfway) == pytest.approx((logit(0.6) + logit(0.5)) / 2)


def results(weight: float, lines: int = 20_000, seed: int = 1) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Lines whose results come true at the blend of a model and a market with a known weight."""
    random = np.random.default_rng(seed)
    market = random.uniform(0.2, 0.8, lines)
    model = 1 / (1 + np.exp(-(logit(market) + random.normal(0, 0.6, lines))))
    truth = 1 / (1 + np.exp(-(weight * logit(model) + (1 - weight) * logit(market))))
    return model, market, random.random(lines) < truth


def test_the_fitted_weight_finds_the_one_the_results_came_from() -> None:
    model, market, won = results(0.3)
    weight = fit_weight(model, market, won)
    assert weight == pytest.approx(0.3, abs=0.06)
    assert log_loss(
        [blend(a, b, weight) for a, b in zip(model, market, strict=True)], won
    ) <= log_loss(market, won)  # fmt: skip


def test_a_model_that_knows_nothing_gets_no_weight() -> None:
    model, market, won = results(0.0)
    assert fit_weight(model, market, won) == pytest.approx(0.0, abs=0.04)
    market_weight, model_weight = weight_test(model, market, won)
    assert market_weight == pytest.approx(1.0, abs=0.1) and model_weight == pytest.approx(0.0, abs=0.06)


def test_the_market_weight_test_sees_a_model_that_knows_something() -> None:
    model, market, won = results(0.5)
    market_weight, model_weight = weight_test(model, market, won)
    assert model_weight == pytest.approx(0.5, abs=0.08) and market_weight == pytest.approx(0.5, abs=0.08)


@pytest.mark.parametrize("case", ["every line won", "split perfectly"])
def test_the_market_weight_test_stays_finite_where_the_results_leave_the_fit_nothing_to_stop_it(
    case: str,
) -> None:
    random = np.random.default_rng(3)
    market = random.uniform(0.3, 0.7, 30)
    model = random.uniform(0.2, 0.8, 30)
    # Every line won, or exactly the lines the model liked more than the market.
    won = np.ones(30, dtype=bool) if case == "every line won" else model > market
    with np.errstate(all="raise"):
        market_weight, model_weight = weight_test(model, market, won)
    assert abs(market_weight) < 10 and abs(model_weight) < 10


def test_a_chance_at_the_end_is_held_off_it_before_its_log_odds_are_taken() -> None:
    assert logit(0.0) == pytest.approx(logit(1e-4)) and np.isfinite(logit(1.0))
    assert log_loss([0.0], [True]) == pytest.approx(-np.log(1e-4))
