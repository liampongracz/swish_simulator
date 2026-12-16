"""Reading the market: cleaning, both vig methods, the line, the median, and thin and one-sided
markets."""

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from swish.common import PricerSettings
from swish.pricer.checks import check_market, failed
from swish.pricer.consensus import (
    ConsensusRow,
    Price,
    Read,
    modal_line,
    power_devig,
    proportional_devig,
    read_market,
    weighted_median,
)
from tests.pricer.helpers import BOOKS, CONFIG, MARKETS, US_BOOKS, decimal, price, two_sided

TAKEN = datetime(2025, 11, 20, 22, 15, tzinfo=UTC)


def read(prices: list[Price], config: PricerSettings = CONFIG) -> Read:
    return read_market(prices, MARKETS, BOOKS, {1: TAKEN, 2: TAKEN}, config)


def row_of(found: Read, market: str, outcome: str, player_id: int | None = None) -> ConsensusRow:
    [row] = [
        one
        for one in found.rows
        if (one.market_key, one.outcome, one.player_id) == (market, outcome, player_id)
    ]
    return row


@pytest.mark.parametrize(
    ("prices", "proportional", "power"),
    [
        ((-110, -110), (0.500, 0.500), (0.500, 0.500)),
        ((-180, 150), (0.616, 0.384), (0.624, 0.376)),
        ((-800, 550), (0.852, 0.148), (0.877, 0.123)),
    ],
)
def test_the_design_table_of_the_two_vig_methods(
    prices: tuple[int, int], proportional: tuple[float, float], power: tuple[float, float]
) -> None:
    implied = np.array([[1 / decimal(prices[0]), 1 / decimal(prices[1])]])
    assert proportional_devig(implied)[0] == pytest.approx(proportional, abs=0.0006)
    assert power_devig(implied)[0] == pytest.approx(power, abs=0.0006)
    assert power_devig(implied)[0].sum() == pytest.approx(1.0)


def test_the_median_counts_each_value_by_its_weight() -> None:
    assert weighted_median([0.50, 0.52, 0.54], [1, 1, 1]) == pytest.approx(0.52)
    assert weighted_median([0.50, 0.52, 0.54, 0.56], [1, 1, 1, 1]) == pytest.approx(0.53)
    # Counted twice, the last is the middle of five.
    assert weighted_median([0.50, 0.52, 0.54, 0.60], [1, 1, 1, 2]) == pytest.approx(0.54)


def test_the_line_most_books_post_and_a_tie_nearer_the_middle() -> None:
    assert modal_line([-4.5, -4.5, -5.0, -4.0]) == -4.5
    # Two books at each of -4.5 and -5.5, and one at -6.5: the middle of all five is -5.5.
    assert modal_line([-4.5, -4.5, -5.5, -5.5, -6.5]) == -5.5
    # Equally near: the lower line.
    assert modal_line([-4.5, -5.5]) == -5.5


def test_the_moneyline_is_the_median_of_the_books_without_their_vig() -> None:
    prices = [
        *two_sided("h2h", None, -180, 150, US_BOOKS[:3]),
        *two_sided("h2h", None, -200, 170, US_BOOKS[3:4]),
        *two_sided("h2h", None, -170, 145, US_BOOKS[4:5]),
    ]
    found = read(prices)
    home, away = row_of(found, "h2h", "home"), row_of(found, "h2h", "away")
    assert home.market_prob == pytest.approx(0.6164, abs=1e-4)
    assert home.market_prob + away.market_prob == pytest.approx(1.0)
    assert home.market_prob_power is not None and home.market_prob_power > home.market_prob
    assert (home.n_books, home.is_thin, home.is_one_sided, home.line) == (5, False, False, None)
    assert home.avg_vig == pytest.approx(np.mean([1 / decimal(-180) + 1 / decimal(150) - 1] * 3 + [
        1 / decimal(-200) + 1 / decimal(170) - 1, 1 / decimal(-170) + 1 / decimal(145) - 1
    ]))  # fmt: skip
    assert failed(check_market(found.quotes)) == []


def test_a_sharp_book_counts_as_many_times_as_the_settings_say() -> None:
    prices = [
        *two_sided("h2h", None, -110, -110, US_BOOKS[:2]),
        *two_sided("h2h", None, -150, 130, ("pinnacle",)),
    ]
    plain = row_of(read(prices), "h2h", "home").market_prob
    doubled = row_of(read(prices, PricerSettings(sharp_weight=2.0)), "h2h", "home").market_prob
    assert plain == pytest.approx(0.5)
    # Pinnacle counted twice is two of four values: the median is halfway to its 58.6 percent.
    assert doubled == pytest.approx((0.5 + (1 / 1.6667) / (1 / 1.6667 + 1 / 2.3)) / 2, abs=1e-3)


def test_a_spread_is_read_at_the_line_most_books_post_and_both_sides_are_written() -> None:
    prices = [
        *two_sided("spreads", -4.5, -110, -110, US_BOOKS[:3]),
        *two_sided("spreads", -5.0, -105, -115, US_BOOKS[3:5]),
    ]
    found = read(prices)
    home, away = row_of(found, "spreads", "home"), row_of(found, "spreads", "away")
    assert (home.line, away.line, home.n_books) == (-4.5, 4.5, 3)
    # Spreads are priced in proportion only.
    assert home.market_prob == pytest.approx(0.5) and home.market_prob_power is None
    # Every clean book stays in the search for the best price, at its own line.
    assert sorted({quote.line or 0.0 for quote in found.quotes}) == [-5.0, -4.5]


def test_cleaning_drops_each_kind_of_bad_price_and_counts_it() -> None:
    stale = TAKEN - timedelta(minutes=16)
    prices = [
        *two_sided("totals", 225.5, -110, -110, US_BOOKS[:3]),
        # One side missing where others post both.
        price(US_BOOKS[3], "totals", "over", 225.5, -110),
        # The two lines don't mirror.
        price(US_BOOKS[4], "totals", "over", 225.5, -110),
        price(US_BOOKS[4], "totals", "under", 226.5, -110),
        # A margin of 20 percent.
        *two_sided("totals", 225.5, -150, -150, US_BOOKS[5:6]),
        # Last updated 16 minutes before the snapshot.
        price(US_BOOKS[6], "totals", "over", 225.5, -110, updated=stale),
        price(US_BOOKS[6], "totals", "under", 225.5, -110, updated=stale),
        # Below zero: an arbitrage.
        *two_sided("totals", 225.5, 110, 110, US_BOOKS[7:8]),
        # A price of 1 or less.
        price(US_BOOKS[8], "totals", "over", 225.5, -110),
        price(US_BOOKS[8], "totals", "under", 225.5, -110).__class__(
            1, US_BOOKS[8], "totals", None, "under", 225.5, 1.0
        ),
        # A player the parser didn't match, and a first-basket market, which isn't priced.
        price(US_BOOKS[0], "player_points", "over", 20.5, -110),
        price(US_BOOKS[0], "player_first_basket", "yes", None, 900, player_id=101),
    ]
    found = read(prices)
    assert found.report.by_reason() == {
        "not_priced": 1,
        "unmatched_player": 1,
        "bad_price": 2,
        "stale": 2,
        "lines_not_mirrored": 2,
        "missing_side": 1,
        "negative_vig": 2,
        "vig_above_cap": 2,
    }
    assert found.report.prices == len(prices) and found.report.kept == 3
    over = row_of(found, "totals", "over")
    assert (over.n_books, over.is_thin) == (3, False)
    assert any("missing side: 1" in line for line in found.report.lines())


def test_fewer_than_three_books_make_a_thin_market() -> None:
    found = read(two_sided("player_points", 24.5, -115, -105, US_BOOKS[:2], player_id=101))
    over = row_of(found, "player_points", "over", 101)
    assert over.is_thin and over.n_books == 2
    # Props keep both methods.
    assert over.market_prob_power is not None


def test_props_take_a_larger_margin_than_game_lines() -> None:
    # 14 percent: over the game lines' cap and under the props'.
    game = read(two_sided("totals", 225.5, -135, -135))
    prop = read(two_sided("player_points", 24.5, -135, -135, player_id=101))
    assert game.rows == [] and game.report.by_reason() == {"vig_above_cap": 10}
    assert len(prop.rows) == 2


def test_a_line_only_one_side_is_posted_at_is_one_sided_with_its_margin_kept() -> None:
    prices = [
        price(book, "player_points_alternate", "over", 29.5, american_price, player_id=101)
        for book, american_price in zip(US_BOOKS[:3], (250, 240, 260), strict=True)
    ]
    prices.append(price(US_BOOKS[0], "player_points_alternate", "over", 34.5, 600, player_id=101))
    found = read(prices)
    rows = sorted(found.rows, key=lambda row: row.line or 0)
    assert [(row.line, row.outcome, row.is_one_sided, row.n_books) for row in rows] == [
        (29.5, "over", True, 3),
        (34.5, "over", True, 1),
    ]
    # The median of the implied probabilities, the margin still in them.
    assert rows[0].market_prob == pytest.approx(1 / 3.5)
    assert rows[0].market_prob_power is None and rows[0].avg_vig is None and rows[1].is_thin


def test_each_line_of_an_alternate_market_is_its_own_row() -> None:
    prices = [
        *two_sided("player_rebounds_alternate", 7.5, 120, -150, US_BOOKS[:3], player_id=101),
        *two_sided("player_rebounds_alternate", 9.5, 250, -330, US_BOOKS[:3], player_id=101),
        *two_sided("player_rebounds", 8.5, -110, -110, US_BOOKS[:3], player_id=101),
    ]
    found = read(prices)
    lines = sorted((row.market_key, row.line, row.outcome) for row in found.rows)
    assert lines == [
        ("player_rebounds", 8.5, "over"),
        ("player_rebounds", 8.5, "under"),
        ("player_rebounds_alternate", 7.5, "over"),
        ("player_rebounds_alternate", 7.5, "under"),
        ("player_rebounds_alternate", 9.5, "over"),
        ("player_rebounds_alternate", 9.5, "under"),
    ]


def milestone_prices() -> list[Price]:
    """Seven books post the yes alone, and one posts both sides."""
    yes_alone = [
        price(book, "player_double_double", "yes", None, american_price, player_id=101)
        for book, american_price in zip(US_BOOKS[:7], (1380, 1100, 1000, 920, 900, 1000, 1100), strict=True)
    ]
    return [*yes_alone, *both_ways(750, -3000)]


def both_ways(yes: int, no: int) -> list[Price]:
    """Hard Rock Bet posting the double-double both ways."""
    return [
        price(US_BOOKS[7], "player_double_double", outcome, None, american_price, player_id=101)
        for outcome, american_price in (("yes", yes), ("no", no))
    ]


def test_a_book_posting_both_sides_makes_the_market_and_one_side_alone_stays_on_offer() -> None:
    found = read(milestone_prices())
    yes = row_of(found, "player_double_double", "yes", 101)
    # The one book posting both sides, with its vig taken off: a market of one book, and thin.
    assert (yes.n_books, yes.is_thin, yes.is_one_sided) == (1, True, False)
    assert yes.market_prob == pytest.approx((1 / 8.5) / (1 / 8.5 + 30 / 31))
    # Nothing is dropped: the seven prices of the yes alone are kept for the best price.
    assert found.report.by_reason() == {} and len(found.quotes) == 8
    assert sum(not quote.two_sided for quote in found.quotes) == 7


def test_a_book_posting_both_sides_dropped_for_its_vig_leaves_a_one_sided_market() -> None:
    prices = [*milestone_prices()[:7], *both_ways(300, -3000)]
    found = read(prices)
    yes = row_of(found, "player_double_double", "yes", 101)
    assert found.report.by_reason() == {"vig_above_cap": 2}
    assert (yes.n_books, yes.is_one_sided) == (7, True)
    assert yes.market_prob == pytest.approx(1 / 11)


def test_a_game_line_with_one_side_alone_is_dropped_wherever_it_is() -> None:
    prices = [
        *two_sided("totals", 225.5, -110, -110, US_BOOKS[:3]),
        # Alone at a line no other book posts.
        price(US_BOOKS[3], "totals", "over", 240.5, 500),
    ]
    found = read(prices)
    assert found.report.by_reason() == {"missing_side": 1}
    assert {quote.line for quote in found.quotes} == {225.5}


def test_the_line_is_chosen_among_the_books_posting_both_sides() -> None:
    prices = [
        *two_sided("player_points", 24.5, -110, -110, US_BOOKS[:3], player_id=101),
        # Four books post the over alone a point higher.
        *(price(book, "player_points", "over", 25.5, 120, player_id=101) for book in US_BOOKS[3:7]),
    ]
    found = read(prices)
    over = row_of(found, "player_points", "over", 101)
    assert (over.line, over.n_books, over.is_one_sided) == (24.5, 3, False)


def test_a_price_without_a_line_where_its_market_is_settled_at_one_is_a_bad_price() -> None:
    good = two_sided("spreads", -3.5, -110, -110, US_BOOKS[:3])
    broken = [
        replace(one, line=line)
        for one, line in zip(
            two_sided("spreads", -3.5, -110, -110, US_BOOKS[3:5]),
            (None, None, math.nan, math.nan),
            strict=True,
        )
    ]
    found = read([*good, *broken])
    assert found.report.by_reason() == {"bad_price": 4}
    assert row_of(found, "spreads", "home").line == -3.5 and row_of(found, "spreads", "home").n_books == 3
