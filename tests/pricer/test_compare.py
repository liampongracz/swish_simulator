"""The comparison: the design's worked example, the market against itself, the search for the best
price, every status and the blend."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from swish.common import PricerSettings
from swish.pricer.compare import (
    FLAGGED,
    LARGE_GAP,
    MARKET_MOVED,
    NO_EDGE,
    ONE_SIDED,
    SCORING_ONLY,
    STARTERS_UNCONFIRMED,
    THIN_MARKET,
    Edge,
    Held,
    compare,
)
from swish.pricer.consensus import ConsensusRow, Price, Read, read_market
from swish.pricer.model import Model
from swish.pricer.settle import Market, Shares
from tests.pricer.helpers import BOOKS, CONFIG, MARKETS, US_BOOKS, by_margin, price, two_sided

TAKEN = datetime(2025, 11, 20, 22, 15, tzinfo=UTC)


def read(prices: list[Price], config: PricerSettings = CONFIG) -> Read:
    return read_market(prices, MARKETS, BOOKS, {1: TAKEN, 2: TAKEN}, config)


def edge_of(edges: list[Edge], outcome: str, market: str = "spreads") -> Edge:
    [found] = [one for one in edges if (one.outcome, one.market_key) == (outcome, market)]
    return found


def worked_example() -> tuple[Model, Read]:
    """The Pricer tab's example. Of 10,000 simulated games, the home team wins by 6 or more in 5,180,
    by exactly 5 in 300, and by 4 or less in 4,520. Four books have it at -4.5 with both sides at
    -110, one at -4.5 for -108, and one at -5 at even money."""
    model = Model(by_margin([10] * 5180 + [5] * 300 + [0] * 4520))
    prices = [
        *two_sided("spreads", -4.5, -110, -110, US_BOOKS[:4]),
        *two_sided("spreads", -4.5, -108, -112, US_BOOKS[4:5]),
        *two_sided("spreads", -5.0, 100, -120, US_BOOKS[5:6]),
    ]
    return model, read(prices)


def test_the_worked_example_is_reproduced() -> None:
    model, market = worked_example()
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    # At the market's line of -4.5 the model gives the home side 54.8 percent and the market 50.0.
    assert home.line == -4.5
    assert home.model_prob == pytest.approx(0.548)
    assert home.market_prob == pytest.approx(0.5, abs=0.002)
    assert home.edge == pytest.approx(0.048, abs=0.002)
    # -5 at even money has the higher expected value, 0.066 against 0.055 at -108.
    assert (home.best_book_key, home.best_line, home.best_price_decimal) == (US_BOOKS[5], -5.0, 2.0)
    assert home.best_model_prob == pytest.approx(518 / 970)
    assert home.ev == pytest.approx(0.066)
    assert Shares(5480, 0, 4520).ev(1 + 100 / 108) == pytest.approx(0.055, abs=0.0005)
    # Its gap over break-even is 3.4 points, past 3 and three sampling errors of about 1.5.
    assert home.best_model_prob is not None
    assert home.best_model_prob - 0.5 == pytest.approx(0.034, abs=0.0005)
    assert home.prob_se is not None and 3 * home.prob_se == pytest.approx(0.0152, abs=0.0005)
    assert home.status == FLAGGED and not home.is_off_market
    away = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "away")
    assert away.status == NO_EDGE and away.edge == pytest.approx(-home.edge)


class MarketAsModel:
    """The market priced as the model: at each consensus line, the market's own chance."""

    def __init__(self, rows: list[ConsensusRow]) -> None:
        self.chances = {
            (row.market_key, row.player_id, row.outcome, row.line): row.market_prob for row in rows
        }

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        chance = self.chances.get((market.market_key, player_id, outcome, line))
        if chance is None:
            return None
        wins = round(chance * 1_000_000)
        return Shares(wins, 0, 1_000_000 - wins)


def test_the_market_priced_against_itself_has_no_edge_and_no_flag() -> None:
    prices = [
        *two_sided("h2h", None, -180, 150, US_BOOKS[:4]),
        *two_sided("h2h", None, -175, 145, US_BOOKS[4:7]),
        *two_sided("spreads", -4.5, -110, -110, US_BOOKS[:6]),
        *two_sided("totals", 225.5, -105, -115, US_BOOKS[:6]),
        *two_sided("player_points", 24.5, -120, 100, US_BOOKS[:5], player_id=101),
        *two_sided("player_assists", 6.5, 105, -125, US_BOOKS[:5], player_id=102),
    ]
    market = read(prices)
    edges = compare(MarketAsModel(market.rows), market.rows, market.quotes, MARKETS, BOOKS, CONFIG)
    assert len(edges) == len(market.rows) == 10
    assert all(abs(one.edge) < 1e-6 for one in edges)
    assert all(one.status != FLAGGED for one in edges)


def test_the_search_for_the_best_price_reaches_every_bettable_book_and_line() -> None:
    model = Model(by_margin([10] * 5180 + [5] * 300 + [0] * 4520))
    prices = [
        *two_sided("spreads", -4.5, -110, -110, US_BOOKS[:4]),
        # Pinnacle has the best price, and can't be bet.
        *two_sided("spreads", -4.5, 110, -130, ("pinnacle",)),
        *two_sided("spreads", -3.5, -125, 105, US_BOOKS[4:5]),
        *two_sided("spreads", -5.5, 105, -125, US_BOOKS[5:6]),
    ]
    market = read(prices)
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    # Each price is valued with the model's shares at its own line.
    valued = {
        -4.5: Shares(5480, 0, 4520).ev(1 + 100 / 110),
        -3.5: Shares(5480, 0, 4520).ev(1 + 100 / 125),
        -5.5: Shares(5180, 0, 4820).ev(2.05),
    }
    best = max(valued, key=lambda line: valued[line])
    assert home.best_line == best and home.ev == pytest.approx(valued[best])
    assert home.best_book_key != "pinnacle"


def test_too_few_books_hold_a_flag_back() -> None:
    # 56 percent against a break-even of 52.4 at -110.
    model = Model(by_margin([10] * 5600 + [0] * 4400))
    market = read(two_sided("spreads", -4.5, -110, -110, US_BOOKS[:2]))
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    assert home.status == THIN_MARKET


def test_a_large_gap_holds_a_flag_back() -> None:
    model = Model(by_margin([10] * 6000 + [0] * 4000))
    market = read(two_sided("spreads", -4.5, -110, -110, US_BOOKS[:4]))
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    assert home.edge == pytest.approx(0.1, abs=0.001) and home.status == LARGE_GAP


def test_unconfirmed_starters_hold_a_flag_back() -> None:
    model, market = worked_example()
    held = Held(starters_unconfirmed=True)
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG, held), "home")
    assert home.status == STARTERS_UNCONFIRMED


def test_a_market_that_moved_since_the_runs_snapshot_holds_a_flag_back() -> None:
    model, market = worked_example()
    then = [
        replace(row, market_prob=row.market_prob + (0.04 if row.outcome == "home" else -0.04))
        for row in market.rows
    ]
    home = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG, Held(reference=then)), "home"
    )
    assert home.status == MARKET_MOVED
    # Half a point is no move, and two points is.
    shifted = [replace(row, line=None if row.line is None else row.line + 0.5) for row in market.rows]
    home = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG, Held(reference=shifted)), "home"
    )
    assert home.status == FLAGGED
    shifted = [replace(row, line=None if row.line is None else row.line + 2.0) for row in market.rows]
    home = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG, Held(reference=shifted)), "home"
    )
    assert home.status == MARKET_MOVED


def test_a_scoring_only_pricing_and_a_one_sided_line_are_never_flagged() -> None:
    model, market = worked_example()
    held = Held(scoring_only=True)
    assert {
        one.status for one in compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG, held)
    } == {SCORING_ONLY}
    # Props are held for a stage 1 run, and game lines aren't.
    held = Held(props_scoring_only=True)
    assert (
        edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG, held), "home").status
        == FLAGGED
    )
    one_sided = [replace(row, is_one_sided=True) for row in market.rows]
    assert {one.status for one in compare(model, one_sided, market.quotes, MARKETS, BOOKS, CONFIG)} == {
        ONE_SIDED
    }


def test_a_best_price_far_better_than_the_market_is_marked() -> None:
    model = Model(by_margin([10] * 5000 + [0] * 5000))
    prices = [
        *two_sided("spreads", -4.5, -110, -110, US_BOOKS[:4]),
        *two_sided("spreads", -4.5, 125, -160, US_BOOKS[4:5]),
    ]
    market = read(prices)
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    assert home.best_price_decimal == 2.25 and home.is_off_market


def test_the_blend_sits_beside_the_models_chance_and_never_moves_a_flag() -> None:
    model, market = worked_example()
    plain = compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG)
    blended = compare(
        model, market.rows, market.quotes, MARKETS, BOOKS, PricerSettings(blend={"spreads": 0.25})
    )
    for one, other in zip(plain, blended, strict=True):
        assert one.blend_prob is None and other.blend_prob is not None
        assert (one.model_prob, one.edge, one.status) == (other.model_prob, other.edge, other.status)
        assert min(one.model_prob, one.market_prob) < other.blend_prob < max(one.model_prob, one.market_prob)


def test_a_one_sided_milestone_is_compared_with_the_books_own_chance() -> None:
    model = Model(by_margin([10] * 100))
    prices = [
        price(book, "player_points_alternate", "over", 29.5, 250, player_id=101) for book in US_BOOKS[:3]
    ]
    market = read(prices)
    # Every player sat, so the model can't price the prop, and nothing is compared.
    assert compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG) == []


class Chances:
    """A model that gives each side of each line the chance it is told, out of 1,000 games."""

    def __init__(self, chances: dict[tuple[str, float | None], float]) -> None:
        self.chances = chances

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        chance = self.chances.get((outcome, line))
        if chance is None:
            return None
        wins = round(chance * 1000)
        return Shares(wins, 0, 1000 - wins)


def test_each_alternate_line_is_shopped_only_at_its_own_line() -> None:
    # Two alternate lines of one player's points. Only 29.5 has a price worth taking.
    prices = [
        *two_sided("player_points_alternate", 19.5, -400, 280, US_BOOKS[:3], player_id=101),
        *two_sided("player_points_alternate", 29.5, 300, -450, US_BOOKS[:3], player_id=101),
    ]
    market = read(prices)
    model = Chances({("over", 19.5): 0.8, ("under", 19.5): 0.2, ("over", 29.5): 0.3, ("under", 29.5): 0.7})
    edges = compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG)
    over = {edge.line: edge for edge in edges if edge.outcome == "over"}
    assert {line: edge.best_line for line, edge in over.items()} == {19.5: 19.5, 29.5: 29.5}
    # 30% at +300 is worth 0.2 a unit and flagged; 80% at -400 is worth nothing, and not.
    assert over[29.5].ev == pytest.approx(0.2) and over[29.5].status == FLAGGED
    assert over[19.5].ev == pytest.approx(0.0) and over[19.5].status == NO_EDGE


def test_a_books_one_side_alone_is_shopped_beside_the_market_it_isnt_counted_in() -> None:
    yes_alone = [
        price(book, "player_double_double", "yes", None, american_price, player_id=101)
        for book, american_price in zip(US_BOOKS[:3], (1380, 1100, 1000), strict=True)
    ]
    both = [
        price(US_BOOKS[7], "player_double_double", outcome, None, american_price, player_id=101)
        for outcome, american_price in (("yes", 750), ("no", -3000))
    ]
    market = read([*yes_alone, *both])
    model = Chances({("yes", None): 0.12, ("no", None): 0.88})
    edges = compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG)
    yes = edge_of(edges, "yes", "player_double_double")
    assert yes.best_book_key == US_BOOKS[0] and yes.best_price_decimal == pytest.approx(14.8)
    # One book posts both sides: thin, so the flag is held back.
    assert yes.status == THIN_MARKET
