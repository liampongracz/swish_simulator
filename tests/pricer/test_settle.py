"""The settle rules: hand-built games with known answers, and draws from a known distribution."""

import math

import numpy as np
import pytest

from swish.pricer.model import Model
from swish.pricer.settle import ABOVE, BELOW, Distribution, Shares, american_of, fair_line
from tests.pricer.helpers import MARKETS, by_margin


def test_a_side_wins_above_the_line_pushes_on_it_and_loses_below() -> None:
    games = Distribution(np.array([1, 2, 3, 3, 4, 5]))
    assert games.shares(3, ABOVE) == Shares(2, 2, 2)
    assert games.shares(3, BELOW) == Shares(2, 2, 2)
    assert games.shares(3.5, ABOVE) == Shares(2, 0, 4)
    assert games.shares(3.5, BELOW) == Shares(4, 0, 2)
    above, on, below = games.shares_at(np.array([0.5, 3.0, 5.5]))
    assert above.tolist() == [6, 2, 0] and on.tolist() == [0, 2, 0] and below.tolist() == [0, 2, 6]


def test_the_number_compared_with_a_price_leaves_the_pushes_out() -> None:
    shares = Shares(518, 30, 452)
    assert shares.win == pytest.approx(0.518) and shares.push == pytest.approx(0.03)
    assert shares.no_push == pytest.approx(518 / 970)
    assert shares.sampling_error == pytest.approx(math.sqrt(518 / 970 * 452 / 970 / 970))
    # Break-even at 1 plus the loss share over the win share.
    assert shares.fair_decimal == pytest.approx(1 + 452 / 518)
    assert shares.ev(2.0) == pytest.approx(0.518 - 0.452)
    assert shares.mirrored() == Shares(452, 30, 518)
    assert Shares(0, 5, 0).no_push is None and Shares(0, 1, 9).fair_american is None


@pytest.mark.parametrize(
    ("decimal", "american"), [(2.0, 100), (1.909090909, -110), (2.5, 150), (1.125, -800)]
)
def test_a_decimal_price_in_american_odds(decimal: float, american: int) -> None:
    assert american_of(decimal) == american


def test_a_sure_thing_has_no_fair_price() -> None:
    assert Shares(10, 0, 0).fair_american is None and Shares(10, 0, 0).fair_decimal == 1.0
    with pytest.raises(ValueError, match="no American odds"):
        american_of(1.0)


def test_a_count_never_below_zero_has_no_line_below_a_half() -> None:
    # A player who never made a three: the over at 0.5 never wins, and -0.5 is no line.
    assert fair_line(Distribution(np.zeros(100))) == 0.5
    assert fair_line(Distribution(np.array([0, 0, 0, 1]))) == 0.5
    # A margin can be below zero.
    assert fair_line(Distribution(np.array([-3, -2, -1, 0]))) == -1.5


def test_the_game_markets_settle_on_the_margin_and_the_total() -> None:
    # Margins of -7, -1, 3, 5, 5 and 12. The totals are 219 where the margin is odd and 220 where it
    # is even.
    model = Model(by_margin([-7, -1, 3, 5, 5, 12]))
    moneyline, spread, total = MARKETS["h2h"], MARKETS["spreads"], MARKETS["totals"]
    assert model.shares(moneyline, None, "home", None) == Shares(4, 0, 2)
    assert model.shares(moneyline, None, "away", None) == Shares(2, 0, 4)
    # The home side at -5 covers when it wins by more than 5, and the visitor at +5 when it doesn't
    # lose by 5 or more.
    assert model.shares(spread, None, "home", -5.0) == Shares(1, 2, 3)
    assert model.shares(spread, None, "away", 5.0) == Shares(3, 2, 1)
    assert model.shares(spread, None, "home", 7.5) == Shares(6, 0, 0)
    assert model.shares(total, None, "over", 219.0) == Shares(1, 5, 0)
    assert model.shares(total, None, "under", 219.5) == Shares(5, 0, 1)


def test_the_fair_line_is_the_half_point_nearest_an_even_chance() -> None:
    assert fair_line(Distribution(np.array([0, 1, 2, 3, 4, 5, 6, 7]))) == 3.5
    model = Model(by_margin([-7, -1, 4, 5, 6, 12]))
    # Half the games are won by more than 4.5, so the home team is a 4.5-point favorite.
    assert model.fair(MARKETS["spreads"]) == -4.5
    assert model.fair(MARKETS["h2h"]) is None


def test_games_from_a_known_distribution_are_priced_within_sampling_error() -> None:
    random = np.random.default_rng(11)
    margins = random.normal(4.0, 12.0, 10_000)
    model = Model(by_margin(np.rint(margins).astype(int).tolist()))
    for line in (-2.5, -4.5, -8.5):
        shares = model.shares(MARKETS["spreads"], None, "home", line)
        assert shares is not None and shares.no_push is not None and shares.sampling_error is not None
        # The margin is rounded, so the home side at -4.5 wins when the drawn margin is above 4.5.
        known = 1 - 0.5 * math.erfc(-(-line - 4.0) / (12.0 * math.sqrt(2)))
        assert abs(shares.no_push - known) < 4 * shares.sampling_error
