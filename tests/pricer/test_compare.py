"""The comparison: the design's worked example, the market against itself, the search for the best
price, every status, and the blend the flag is read on.

The worked example and the holds are shown at ``MODEL_ALONE``, where the blend is the model's own
chance, so their numbers are the design's."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from swish.common import PricerSettings, PricingRules
from swish.pricer.blend import blend, blend_at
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
from tests.pricer.helpers import BOOKS, CONFIG, MARKETS, MODEL_ALONE, US_BOOKS, by_margin, price, two_sided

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
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE), "home")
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
    away = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE), "away")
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
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE), "home")
    assert home.status == THIN_MARKET


def test_a_large_gap_holds_a_flag_back() -> None:
    model = Model(by_margin([10] * 6000 + [0] * 4000))
    market = read(two_sided("spreads", -4.5, -110, -110, US_BOOKS[:4]))
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE), "home")
    assert home.edge == pytest.approx(0.1, abs=0.001) and home.status == LARGE_GAP


def test_unconfirmed_starters_hold_a_flag_back() -> None:
    model, market = worked_example()
    held = Held(starters_unconfirmed=True)
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE, held), "home")
    assert home.status == STARTERS_UNCONFIRMED


def test_a_market_that_moved_since_the_runs_snapshot_holds_a_flag_back() -> None:
    model, market = worked_example()
    then = [
        replace(row, market_prob=row.market_prob + (0.04 if row.outcome == "home" else -0.04))
        for row in market.rows
    ]
    home = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE, Held(reference=then)), "home"
    )
    assert home.status == MARKET_MOVED
    # Half a point is no move, and two points is.
    shifted = [replace(row, line=None if row.line is None else row.line + 0.5) for row in market.rows]
    home = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE, Held(reference=shifted)),
        "home",
    )
    assert home.status == FLAGGED
    shifted = [replace(row, line=None if row.line is None else row.line + 2.0) for row in market.rows]
    home = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE, Held(reference=shifted)),
        "home",
    )
    assert home.status == MARKET_MOVED


def test_a_scoring_only_pricing_and_a_one_sided_line_are_never_flagged() -> None:
    model, market = worked_example()
    held = Held(scoring_only=True)
    assert {
        one.status for one in compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE, held)
    } == {SCORING_ONLY}
    # Props are held for a stage 1 run, and game lines aren't.
    held = Held(props_scoring_only=True)
    assert (
        edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE, held), "home").status
        == FLAGGED
    )
    one_sided = [replace(row, is_one_sided=True) for row in market.rows]
    assert {one.status for one in compare(model, one_sided, market.quotes, MARKETS, BOOKS, MODEL_ALONE)} == {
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


def test_the_blend_is_stored_beside_the_models_chance_at_the_markets_line() -> None:
    model, market = worked_example()
    plain = compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG)
    blended = compare(
        model, market.rows, market.quotes, MARKETS, BOOKS, PricerSettings(blend={"spreads": 0.25})
    )
    for one, other in zip(plain, blended, strict=True):
        assert one.blend_prob is None and other.blend_prob is not None
        assert (one.model_prob, one.edge) == (other.model_prob, other.edge)
        assert other.blend_prob == pytest.approx(blend(one.model_prob, one.market_prob, 0.25))
        assert min(one.model_prob, one.market_prob) < other.blend_prob < max(one.model_prob, one.market_prob)


def test_a_market_with_no_blend_weight_is_never_flagged_and_can_still_be_off_the_market() -> None:
    # The worked example's 3.4 points over the break-even, and a model 10 points from the market.
    model, market = worked_example()
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    assert home.blend_prob is None and home.status == NO_EDGE
    model = Model(by_margin([10] * 6000 + [0] * 4000))
    prices = [
        *two_sided("spreads", -4.5, -110, -110, US_BOOKS[:4]),
        *two_sided("spreads", -4.5, 125, -160, US_BOOKS[4:5]),
    ]
    market = read(prices)
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG), "home")
    assert home.status == NO_EDGE and home.is_off_market
    # The weight of another market gives this one nothing.
    other = PricerSettings(blend={"player_points": 1.0})
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, other), "home")
    assert home.status == NO_EDGE


def points_over(chance: float, games: int = 10_000) -> "Chances":
    """A model in which a player goes over 24.5 points in this share of the games."""
    return Chances({("over", 24.5): chance, ("under", 24.5): 1 - chance}, games)


def test_a_prop_is_flagged_on_the_blend_and_not_on_the_models_own_chance() -> None:
    market = read(two_sided("player_points", 24.5, -110, -110, US_BOOKS[:4], player_id=101))
    break_even = 1 / (1 + 100 / 110)
    wide = PricingRules(max_vig=0.15, moved_line=1.0, large_gap=0.30)

    def over(chance: float, weight: float, rules: PricingRules = wide) -> Edge:
        config = PricerSettings(props=rules, blend={"player_points": weight})
        edges = compare(points_over(chance), market.rows, market.quotes, MARKETS, BOOKS, config)
        return edge_of(edges, "over", "player_points")

    # 60 percent against a market at 50: the model alone is 7.6 points over the break-even, and
    # the blend with a fifth of its weight on the model is under it.
    assert 0.6 - break_even == pytest.approx(0.076, abs=0.001)
    assert blend(0.6, 0.5, 0.2) < break_even
    assert over(0.6, 0.2).status == NO_EDGE
    # 75 percent: the blend is 3.1 points over the break-even, and the bet is flagged.
    assert blend(0.75, 0.5, 0.2) - break_even == pytest.approx(0.031, abs=0.001)
    flagged = over(0.75, 0.2)
    assert flagged.status == FLAGGED and flagged.edge == pytest.approx(0.25, abs=0.001)
    assert flagged.blend_prob == pytest.approx(blend(0.75, 0.5, 0.2), abs=1e-3)
    # 74 percent leaves the blend 2.8 points over: under the flag's 3.
    assert blend(0.74, 0.5, 0.2) - break_even < 0.03
    assert over(0.74, 0.2).status == NO_EDGE
    # The large gap is read on the model's own edge at the market's line: 25 points is held by a
    # limit of 8 and of 20, and not by one of 30.
    for limit, status in ((0.08, LARGE_GAP), (0.20, LARGE_GAP), (0.30, FLAGGED)):
        rules = PricingRules(max_vig=0.15, moved_line=1.0, large_gap=limit)
        assert over(0.75, 0.2, rules).status == status


def test_the_flag_reads_the_blend_at_the_line_of_the_best_price() -> None:
    # Four books at 24.5 and one at 22.5 with a price worth more. The model gives the over 70
    # percent at 24.5 and 80 at 22.5.
    prices = [
        *two_sided("player_points", 24.5, -110, -110, US_BOOKS[:4], player_id=101),
        *two_sided("player_points", 22.5, -115, -105, US_BOOKS[4:5], player_id=101),
    ]
    market = read(prices)
    model = Chances(
        {("over", 24.5): 0.7, ("under", 24.5): 0.3, ("over", 22.5): 0.8, ("under", 22.5): 0.2}, 10_000
    )
    config = PricerSettings(
        props=PricingRules(max_vig=0.15, moved_line=1.0, large_gap=0.30), blend={"player_points": 0.2}
    )
    over = edge_of(
        compare(model, market.rows, market.quotes, MARKETS, BOOKS, config), "over", "player_points"
    )
    assert (over.line, over.best_line) == (24.5, 22.5)
    assert over.model_prob == pytest.approx(0.7) and over.best_model_prob == pytest.approx(0.8)
    assert over.blend_prob is not None
    # The market's 50 percent at 24.5 is moved to 22.5 by the model's own 10 points between them.
    there = blend_at(0.8, 0.7, over.market_prob, 0.2)
    assert there == pytest.approx(blend(0.8, over.market_prob + 0.1, 0.2))
    assert over.blend_prob == pytest.approx(blend(0.7, over.market_prob, 0.2))
    # At the best line the blend is 11 points over the break-even of -115. The blend at the
    # market's line is under 2 points over the break-even of the -110 there, which is no flag.
    assert there - 115 / 215 == pytest.approx(0.111, abs=0.002)
    assert over.blend_prob - 110 / 210 < 0.02
    assert over.status == FLAGGED
    # What the flag was decided on is kept, to the last digit, with the profit it gives.
    assert over.best_model_prob is not None and over.best_price_decimal is not None
    assert over.best_blend_prob == blend_at(over.best_model_prob, over.model_prob, over.market_prob, 0.2)
    assert over.blend_ev == pytest.approx(over.best_blend_prob * (1 + 100 / 115) - 1)
    assert over.ev is not None and over.blend_ev is not None and over.blend_ev < over.ev


def test_the_blends_expected_profit_gives_the_stake_back_on_a_push() -> None:
    """The worked example, with a third of the weight on the model. The best price for the home side is
    -5 at even money, and the game lands on 5 in 3 percent of the simulated games."""
    model, market = worked_example()
    config = PricerSettings(blend={"spreads": 1 / 3})
    home = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, config), "home")
    assert (home.best_line, home.best_price_decimal) == (-5.0, 2.0)
    assert home.best_blend_prob == blend_at(518 / 970, home.model_prob, home.market_prob, 1 / 3)
    assert home.best_blend_prob is not None
    assert home.blend_ev == (1 - 0.03) * (home.best_blend_prob * 2.0 - 1)
    # The same thing counted out: the blend's share of the decided games won, the rest of them lost.
    won = 0.97 * home.best_blend_prob
    assert home.blend_ev == pytest.approx(won * 1.0 - (0.97 - won))
    # With all the weight on the model it is the model's own expected profit.
    alone = edge_of(compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE), "home")
    assert alone.blend_ev == pytest.approx(alone.ev) and alone.ev == pytest.approx(0.066)


def test_a_side_with_no_weight_or_no_best_price_has_no_blend_there() -> None:
    model, market = worked_example()
    for one in compare(model, market.rows, market.quotes, MARKETS, BOOKS, CONFIG):
        assert one.best_book_key is not None and one.best_blend_prob is None and one.blend_ev is None
    # The sharp book alone can't be bet at, so its market has a blend and no best price.
    sharp = next(key for key, book in BOOKS.items() if not book.is_bettable)
    alone = read(two_sided("spreads", -4.5, -110, -110, [sharp]))
    for one in compare(model, alone.rows, alone.quotes, MARKETS, BOOKS, MODEL_ALONE):
        assert one.best_book_key is None and one.blend_prob is not None
        assert one.best_blend_prob is None and one.blend_ev is None


def test_the_blends_sampling_error_is_the_models_times_the_weight() -> None:
    # 100 simulated games: 70 percent has a sampling error of 4.6 points.
    market = read(two_sided("player_points", 24.5, -110, -110, US_BOOKS[:4], player_id=101))
    model = points_over(0.7, games=100)

    def over(sampling_errors: float) -> Edge:
        rules = PricingRules(
            max_vig=0.15, moved_line=1.0, large_gap=0.30, flag_sampling_errors=sampling_errors
        )
        config = PricerSettings(props=rules, blend={"player_points": 0.5})
        edges = compare(model, market.rows, market.quotes, MARKETS, BOOKS, config)
        return edge_of(edges, "over", "player_points")

    three = over(3.0)
    assert three.prob_se is not None and three.prob_se == pytest.approx(0.0458, abs=0.0001)
    gap = blend(0.7, three.market_prob, 0.5) - 1 / (1 + 100 / 110)
    # The blend is 8 points over the break-even: under three of the model's sampling errors, and
    # over three of the blend's, which are half as large.
    assert 3 * 0.5 * three.prob_se < gap < 3 * three.prob_se
    assert three.status == FLAGGED
    assert 4 * 0.5 * three.prob_se > gap
    assert over(4.0).status == NO_EDGE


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

    def __init__(self, chances: dict[tuple[str, float | None], float], games: int = 1000) -> None:
        self.chances = chances
        self.games = games

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        chance = self.chances.get((outcome, line))
        if chance is None:
            return None
        wins = round(chance * self.games)
        return Shares(wins, 0, self.games - wins)


def test_each_alternate_line_is_shopped_only_at_its_own_line() -> None:
    # Two alternate lines of one player's points. Only 29.5 has a price worth taking.
    prices = [
        *two_sided("player_points_alternate", 19.5, -400, 280, US_BOOKS[:3], player_id=101),
        *two_sided("player_points_alternate", 29.5, 300, -450, US_BOOKS[:3], player_id=101),
    ]
    market = read(prices)
    model = Chances({("over", 19.5): 0.8, ("under", 19.5): 0.2, ("over", 29.5): 0.3, ("under", 29.5): 0.7})
    edges = compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE)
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
    edges = compare(model, market.rows, market.quotes, MARKETS, BOOKS, MODEL_ALONE)
    yes = edge_of(edges, "yes", "player_double_double")
    assert yes.best_book_key == US_BOOKS[0] and yes.best_price_decimal == pytest.approx(14.8)
    # One book posts both sides: thin, so the flag is held back.
    assert yes.status == THIN_MARKET
