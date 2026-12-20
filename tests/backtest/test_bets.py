"""Bets scored against the close and against what happened: closing line value and profit."""

from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import numpy as np
import pytest

from swish.backtest.bets import (
    ALTERNATE,
    ALTERNATES,
    GAME_LINES,
    HISTORY,
    LOSS,
    NO_CLOSE,
    NO_HISTORY,
    ONE_SIDED_CLOSE,
    PROPS,
    PUSH,
    RULES,
    SAME_LINE,
    UNSETTLED,
    VOID,
    WIN,
    Around,
    Bet,
    Results,
    bet_of,
    closes_of,
    closing_price,
    joined,
    kin_of,
    moved_chance,
    player_line,
    scored,
    scores_of,
    segments,
    settle,
    summarize,
    table_from_rows,
    table_of,
)
from swish.backtest.bets_report import confirmed, report_lines
from swish.pricer.compare import (
    FLAGGED,
    LARGE_GAP,
    NO_EDGE,
    SCORING_ONLY,
    THIN_MARKET,
    Edge,
)
from swish.pricer.consensus import ConsensusRow
from swish.pricer.settle import ABOVE, BELOW
from tests.pricer.helpers import BOOKS, CONFIG, MARKETS, US_BOOKS

DAY = date(2025, 1, 10)
GAME = "0022400500"
PLAYER = 101
KIN = kin_of(MARKETS)
NOTHING = Around([])


def edge(
    market: str = "player_points",
    outcome: str = "over",
    line: float | None = 24.5,
    model: float = 0.60,
    market_prob: float = 0.52,
    status: str = FLAGGED,
    price: float | None = 1.95,
    **change: Any,
) -> Edge:
    """One side as the pricer set it beside the market, the best price at the market's own line."""
    is_player = MARKETS[market].is_player
    fields: dict[str, Any] = {
        "snapshot_id": 1,
        "market_key": market,
        "player_id": PLAYER if is_player else None,
        "outcome": outcome,
        "line": line,
        "model_prob": model,
        "market_prob": market_prob,
        "edge": model - market_prob,
        "blend_prob": None,
        "best_book_key": US_BOOKS[0],
        "best_line": line,
        "best_price_decimal": price,
        "best_model_prob": model,
        "prob_se": 0.01,
        "ev": None,
        "is_off_market": False,
        "status": status,
    }
    return Edge(**(fields | change))


def bet(day: date = DAY, cutoff: str = "pre_tip", game_id: str = GAME, **how: Any) -> Bet:
    flags = {
        name: how.pop(name)
        for name in ("is_thin", "is_one_sided", "starters_unconfirmed", "stale")
        if name in how
    }
    config = how.pop("config", CONFIG)
    made = bet_of(day, game_id, cutoff, edge(**how), config, **flags)
    assert made is not None
    return made


def row(
    market: str,
    outcome: str,
    line: float | None,
    chance: float,
    *,
    player_id: int | None = None,
    thin: bool = False,
    one_sided: bool = False,
) -> ConsensusRow:
    """One side of a closing market as the pricer read it."""
    if player_id is None and MARKETS[market].is_player:
        player_id = PLAYER
    return ConsensusRow(
        9, market, player_id, outcome, line, chance, None, 1 if thin else 5, 0.045, thin, one_sided
    )


def close_of(*rows: ConsensusRow) -> dict[tuple[str, int | None], list[ConsensusRow]]:
    return closes_of((GAME, one) for one in rows).get(GAME, {})


def chance_at(
    market: str, outcome: str, line: float | None, close: Any, around: Around = NOTHING
) -> tuple[float | None, str, bool]:
    found = closing_price(
        MARKETS[market], PLAYER if MARKETS[market].is_player else None, outcome, line, close, MARKETS, KIN,
        around, CONFIG,
    )  # fmt: skip
    return found.chance, found.how, found.is_thin


def totals_history(count: int = 1) -> Around:
    """Past totals around closing lines on a half: of every 8 games, 1 lands half a point over, 1 a
    point and a half over, 2 five and a half over, 1 half a point under and 3 two and a half under."""
    apart = [0.5, 1.5, 5.5, 5.5, -0.5, -2.5, -2.5, -2.5]
    return Around([("totals", 220.5, 220.5 + one) for one in apart * (50 * count)])


def test_a_bet_at_the_closing_line_is_scored_against_the_closes_own_chance() -> None:
    close = close_of(row("player_points", "over", 24.5, 0.56), row("player_points", "under", 24.5, 0.44))
    made = scored(bet(price=2.0), close, None, MARKETS, KIN, NOTHING, CONFIG)

    # The price breaks even at 50 percent and the market closed at 56, so the bet beat the close by 6.
    assert (made.close_prob, made.close_how, made.close_thin) == (0.56, SAME_LINE, False)
    assert made.break_even == 0.5
    assert made.clv == pytest.approx(0.06)
    # The under at the same price was made 6 points worse than the close.
    under = scored(bet(outcome="under", price=2.0), close, None, MARKETS, KIN, NOTHING, CONFIG)
    assert under.clv == pytest.approx(-0.06)


def test_the_closing_chance_is_read_at_the_line_the_price_was_taken_at_not_the_markets() -> None:
    # The market stood at 24.5 when it was priced, and the best price was a book's at 25.5.
    made = bet(best_line=25.5, best_model_prob=0.55, price=2.1)
    close = close_of(
        row("player_points", "over", 25.5, 0.50),
        row("player_points", "under", 25.5, 0.50),
    )

    assert scored(made, close, None, MARKETS, KIN, NOTHING, CONFIG).clv == pytest.approx(0.5 - 1 / 2.1)


def test_a_line_that_moved_is_read_from_the_closes_alternate_lines_where_they_have_it() -> None:
    close = close_of(
        row("player_points", "over", 26.5, 0.50),
        row("player_points", "under", 26.5, 0.50),
        row("player_points_alternate", "over", 24.5, 0.61),
        row("player_points_alternate", "under", 24.5, 0.39),
    )

    assert chance_at("player_points", "over", 24.5, close) == (0.61, ALTERNATE, False)
    assert chance_at("player_points", "under", 24.5, close) == (0.39, ALTERNATE, False)
    # A bet on an alternate line that the standard market closed at is read from the standard one.
    assert chance_at("player_points_alternate", "over", 26.5, close) == (0.50, SAME_LINE, False)


def test_a_closing_alternate_line_with_one_side_alone_isnt_a_chance() -> None:
    # Most alternate lines post only the over, whose price still has the book's margin in it.
    close = close_of(
        row("player_points", "over", 26.5, 0.50),
        row("player_points", "under", 26.5, 0.50),
        row("player_points_alternate", "over", 24.5, 0.66, one_sided=True),
    )

    # With no history to move the standard line by, the bet has no closing chance.
    assert chance_at("player_points", "over", 24.5, close) == (None, NO_HISTORY, False)
    one_side = close_of(row("player_points_alternate", "over", 24.5, 0.66, one_sided=True))
    assert chance_at("player_points_alternate", "over", 24.5, one_side) == (None, ONE_SIDED_CLOSE, False)


def test_a_game_with_no_close_of_the_market_has_no_closing_chance() -> None:
    close = close_of(row("player_rebounds", "over", 8.5, 0.5), row("player_rebounds", "under", 8.5, 0.5))

    assert chance_at("player_points", "over", 24.5, close) == (None, NO_CLOSE, False)
    assert chance_at("player_points", "over", 24.5, {}) == (None, NO_CLOSE, False)
    # Another player's close is not this player's.
    other = close_of(row("player_points", "over", 24.5, 0.5, player_id=202))
    assert chance_at("player_points", "over", 24.5, other) == (None, NO_CLOSE, False)


def test_a_moneyline_and_a_yes_or_no_market_have_no_line_to_move() -> None:
    close = close_of(
        row("h2h", "home", None, 0.63),
        row("h2h", "away", None, 0.37),
        row("player_double_double", "yes", None, 0.3, one_sided=True),
    )

    assert chance_at("h2h", "away", None, close) == (0.37, SAME_LINE, False)
    assert chance_at("player_double_double", "yes", None, close) == (None, ONE_SIDED_CLOSE, False)
    assert chance_at("player_triple_double", "yes", None, close) == (None, NO_CLOSE, False)


def test_a_total_that_moved_is_scored_from_how_totals_have_fallen_around_closing_lines() -> None:
    around = totals_history()
    close = close_of(row("totals", "over", 220.5, 0.5), row("totals", "under", 220.5, 0.5))

    # The close has the total over 220.5 half the time. Of past totals over their closing line, half
    # were over it by more than 2, so the total is over 222.5 a quarter of the time.
    assert chance_at("totals", "over", 222.5, close, around)[0] == pytest.approx(0.25)
    assert chance_at("totals", "under", 222.5, close, around)[0] == pytest.approx(0.75)
    assert chance_at("totals", "over", 222.5, close, around)[1:] == (HISTORY, False)
    # Of past totals under their closing line, a quarter were under it by less than 2.
    assert chance_at("totals", "over", 218.5, close, around)[0] == pytest.approx(0.625)
    assert chance_at("totals", "under", 218.5, close, around)[0] == pytest.approx(0.375)
    # The line the market closed at needs no history.
    assert chance_at("totals", "over", 220.5, close, around) == (0.5, SAME_LINE, False)


def test_a_moved_line_keeps_the_closes_own_lean() -> None:
    around = totals_history()
    # The close leans to the over: 60 percent. History says only where a total lands on each side
    # of the line, so the over at 222.5 is 60 percent times the half that land more than 2 over.
    close = close_of(row("totals", "over", 220.5, 0.6), row("totals", "under", 220.5, 0.4))

    assert chance_at("totals", "over", 222.5, close, around)[0] == pytest.approx(0.30)
    assert chance_at("totals", "over", 218.5, close, around)[0] == pytest.approx(0.6 + 0.4 * 0.25)


def test_a_moved_line_on_a_whole_number_is_given_no_push() -> None:
    above, below, on = np.array([0.5, 1.5, 5.5, 5.5]), np.array([-2.5, -2.5, -2.5, -0.5]), 0.0

    # At 222, a point and a half above the close: a quarter of the overs land on it and half beyond.
    chance = moved_chance(ABOVE, 220.5, 0.5, 222.0, (above, below, on), least_beyond=1)
    assert chance == pytest.approx(0.25 / (1 - 0.125))
    chance = moved_chance(BELOW, 220.5, 0.5, 222.0, (above, below, on), least_beyond=1)
    assert chance == pytest.approx(0.625 / (1 - 0.125))
    # A close on a whole number pushed a tenth of the time, and its results fall whole points from
    # it. At the same line the chance is the close's own.
    above, below = np.array([1.0, 2.0, 6.0, 6.0]), np.array([-3.0, -3.0, -3.0, -1.0])
    assert moved_chance(ABOVE, 220.0, 0.55, 220.0, (above, below, 0.1), least_beyond=1) == pytest.approx(0.55)
    # Half a point up, the pushes at the closing line are losses for the over.
    assert moved_chance(ABOVE, 220.0, 0.5, 220.5, (above, below, 0.1), least_beyond=1) == pytest.approx(
        0.9 * 0.5
    )
    assert moved_chance(BELOW, 220.0, 0.5, 220.5, (above, below, 0.1), least_beyond=1) == pytest.approx(
        0.1 + 0.9 * 0.5
    )
    # A point up, the quarter of the overs that landed a point over now push.
    assert moved_chance(ABOVE, 220.0, 0.5, 221.0, (above, below, 0.1), least_beyond=1) == pytest.approx(
        0.9 * 0.5 * 0.75 / (1 - 0.9 * 0.5 * 0.25)
    )


def test_a_spread_that_moved_is_read_on_the_home_margin_from_either_side() -> None:
    # Past home margins around closing spreads on a half: 2 of 4 above land within 2 points, and 1
    # of 4 below.
    apart = [0.5, 1.5, 5.5, 5.5, -0.5, -2.5, -2.5, -2.5]
    around = Around([("spreads", 5.5, 5.5 + one) for one in apart * 50])
    # The game closed with the home team giving 5.5.
    close = close_of(row("spreads", "home", -5.5, 0.5), row("spreads", "away", 5.5, 0.5))

    # A bet on the home team giving 3.5 wins when the margin is above 3.5: the half above 5.5, and
    # the quarter of the rest that fell short of 5.5 by less than 2.
    assert chance_at("spreads", "home", -3.5, close, around)[0] == pytest.approx(0.625)
    assert chance_at("spreads", "away", 3.5, close, around)[0] == pytest.approx(0.375)
    # The away team getting 7.5 wins when the margin is below 7.5.
    assert chance_at("spreads", "away", 7.5, close, around)[0] == pytest.approx(0.75)
    assert chance_at("spreads", "home", -7.5, close, around)[0] == pytest.approx(0.25)


def test_a_moved_line_with_too_few_past_results_has_no_closing_chance() -> None:
    few = Around([("totals", 220.5, 221.0), ("totals", 220.5, 219.0)] * 50)
    close = close_of(row("totals", "over", 220.5, 0.5), row("totals", "under", 220.5, 0.5))

    assert few.count("totals") == 100
    assert chance_at("totals", "over", 222.5, close, few) == (None, NO_HISTORY, False)
    # Lines on a whole number are kept apart from lines on a half, since only they can push.
    whole = close_of(row("totals", "over", 220.0, 0.5), row("totals", "under", 220.0, 0.5))
    assert chance_at("totals", "over", 222.5, whole, totals_history()) == (None, NO_HISTORY, False)


def test_a_prop_that_moved_reads_the_closes_nearest_its_line() -> None:
    # Points props that closed near 8.5 landed half a point or a point and a half from the line, and
    # those that closed near 25.5 two and a half or five and a half from it.
    rows = [("player_points", 8.5, 8.5 + one) for one in (0.5, 1.5, -0.5, -1.5) * 50]
    rows += [("player_points", 25.5, 25.5 + one) for one in (2.5, 5.5, -2.5, -5.5) * 50]
    around = Around(rows)
    low = close_of(row("player_points", "over", 8.5, 0.5), row("player_points", "under", 8.5, 0.5))
    high = close_of(row("player_points", "over", 25.5, 0.5), row("player_points", "under", 25.5, 0.5))

    # A point up from 8.5 is past half of the results over such a line, and from 25.5 past none.
    assert chance_at("player_points", "over", 9.5, low, around)[0] == pytest.approx(0.25)
    assert chance_at("player_points", "over", 26.5, high, around)[0] == pytest.approx(0.5)


def test_a_line_further_out_than_past_results_fell_has_no_closing_chance() -> None:
    around = totals_history()
    close = close_of(row("totals", "over", 220.5, 0.5), row("totals", "under", 220.5, 0.5))

    # No past total was 6 over its closing line, or 3 under it. The count would call the over at
    # 226.5 impossible and the under at 217.5 too, on the word of 400 games.
    assert chance_at("totals", "over", 226.5, close, around) == (None, NO_HISTORY, False)
    assert chance_at("totals", "under", 217.5, close, around) == (None, NO_HISTORY, False)
    # As far out as some results fell, there is a chance: a quarter of the totals were 5.5 over.
    assert chance_at("totals", "over", 225.5, close, around)[0] == pytest.approx(0.25)
    # Fewer results that far out than the floor is no history either.
    above, below = np.array([0.5, 1.5, 5.5, 5.5]), np.array([-2.5, -2.5, -2.5, -0.5])
    assert moved_chance(ABOVE, 220.5, 0.5, 225.0, (above, below, 0.0), least_beyond=2) == pytest.approx(0.25)
    assert moved_chance(ABOVE, 220.5, 0.5, 225.0, (above, below, 0.0), least_beyond=3) is None
    assert moved_chance(BELOW, 220.5, 0.5, 218.5, (above, below, 0.0), least_beyond=3) == pytest.approx(0.375)
    assert moved_chance(BELOW, 220.5, 0.5, 218.5, (above, below, 0.0), least_beyond=4) is None
    # A line that the furthest results landed on has none beyond it: they would all push.
    assert moved_chance(ABOVE, 220.5, 0.5, 226.0, (above, below, 0.0), least_beyond=1) is None


def test_a_close_that_isnt_thin_is_taken_before_one_that_is_at_the_same_line() -> None:
    # One book posted both sides of the alternate line at 24.5, and the standard market closed at
    # the same line with five.
    close = close_of(
        row("player_points_alternate", "over", 24.5, 0.60, thin=True),
        row("player_points_alternate", "under", 24.5, 0.40, thin=True),
        row("player_points", "over", 24.5, 0.55),
        row("player_points", "under", 24.5, 0.45),
    )

    assert chance_at("player_points_alternate", "over", 24.5, close) == (0.55, SAME_LINE, False)
    assert chance_at("player_points", "over", 24.5, close) == (0.55, SAME_LINE, False)
    # The other way about: a thin standard close, and an alternate line with five books.
    other = close_of(
        row("player_points", "over", 24.5, 0.55, thin=True),
        row("player_points", "under", 24.5, 0.45, thin=True),
        row("player_points_alternate", "over", 24.5, 0.60),
        row("player_points_alternate", "under", 24.5, 0.40),
    )
    assert chance_at("player_points", "over", 24.5, other) == (0.60, ALTERNATE, False)
    assert chance_at("player_points_alternate", "over", 24.5, other) == (0.60, SAME_LINE, False)
    # With thin closes alone at the line, the standard market's is the one marked.
    thin = close_of(
        row("player_points_alternate", "over", 24.5, 0.60, thin=True),
        row("player_points", "over", 24.5, 0.55, thin=True),
    )
    assert chance_at("player_points_alternate", "over", 24.5, thin) == (0.55, SAME_LINE, True)


def test_a_thin_close_is_marked_and_left_out_of_closing_line_value() -> None:
    close = close_of(
        row("player_points", "over", 24.5, 0.56, thin=True),
        row("player_points", "under", 24.5, 0.44, thin=True),
    )
    made = scored(bet(price=2.0), close, None, MARKETS, KIN, NOTHING, CONFIG)

    assert (made.close_prob, made.close_how, made.close_thin) == (0.56, SAME_LINE, True)
    table = table_of([made], MARKETS, BOOKS)
    assert np.isnan(table.clv[0])
    assert summarize(table).closes == 0 and summarize(table).bets == 1


def test_a_side_wins_loses_or_pushes_on_the_number_its_market_settles_on() -> None:
    points, spreads, totals = MARKETS["player_points"], MARKETS["spreads"], MARKETS["totals"]

    assert settle(points, "over", 24.5, 25) == WIN
    assert settle(points, "under", 24.5, 25) == LOSS
    assert settle(points, "over", 25.0, 25) == PUSH
    # The home team won by 4: it covers 3.5 and not 4.5, and pushes at 4.
    assert settle(spreads, "home", -3.5, 4) == WIN
    assert settle(spreads, "away", 3.5, 4) == LOSS
    assert settle(spreads, "home", -4.5, 4) == LOSS
    assert settle(spreads, "away", 4.5, 4) == WIN
    assert settle(spreads, "home", -4.0, 4) == PUSH
    assert settle(MARKETS["h2h"], "away", None, 4) == LOSS
    assert settle(totals, "under", 221.5, 220) == WIN
    assert settle(MARKETS["player_double_double"], "yes", None, 1.0) == WIN
    assert settle(MARKETS["player_double_double"], "no", None, 1.0) == LOSS


def test_a_players_line_has_the_sums_and_the_double_double() -> None:
    line = player_line([22, 11, 9, 3, 1, 2, 4, 8, 3, 4])

    assert line["points_rebounds_assists"] == 42 and line["blocks_steals"] == 3
    assert (line["double_double"], line["triple_double"]) == (1.0, 0.0)
    assert line["threes_made"] == 3 and line["free_throws_attempted"] == 4
    # A box score without a count leaves it out, with every sum made of it.
    partial = player_line([22, 11, None, 3, 1, 2, 4, 8, 3, 4])
    assert "assists" not in partial and "points_assists" not in partial and "double_double" not in partial
    assert partial["points_rebounds"] == 33


def test_a_prop_of_a_player_who_didnt_play_is_void_and_left_out_of_everything() -> None:
    results = Results(4.0, 220.0, {202: player_line([30, 5, 5, 2, 1, 1, 2, 10, 8, 9])})
    close = close_of(row("player_points", "over", 24.5, 0.56), row("player_points", "under", 24.5, 0.44))
    sat = scored(bet(), close, results, MARKETS, KIN, NOTHING, CONFIG)
    played = scored(
        bet(player_id=202, price=2.0),
        close_of(row("player_points", "over", 24.5, 0.56, player_id=202)),
        results,
        MARKETS,
        KIN,
        NOTHING,
        CONFIG,
    )

    assert (sat.result, sat.profit) == (VOID, None)
    assert (played.result, played.profit) == (WIN, 1.0)
    table = table_of([sat, played], MARKETS, BOOKS)
    whole = summarize(table)
    # The void bet had a close, and counts in neither the closing line value nor the profit.
    assert (whole.bets, whole.void, whole.closes, whole.settled) == (1, 1, 1, 1)
    assert whole.clv == pytest.approx(0.06) and whole.roi == pytest.approx(1.0)


def test_a_game_with_no_result_yet_leaves_its_bets_unsettled() -> None:
    made = scored(bet(), {}, None, MARKETS, KIN, NOTHING, CONFIG)

    assert (made.result, made.profit, made.clv) == (UNSETTLED, None, None)
    # A statistic the box score doesn't have leaves the bet unsettled too.
    results = Results(4.0, 220.0, {PLAYER: {"points": 30.0}})
    rebounds = scored(bet(market="player_rebounds", line=8.5), {}, results, MARKETS, KIN, NOTHING, CONFIG)
    assert rebounds.result == UNSETTLED
    assert scored(bet(), {}, results, MARKETS, KIN, NOTHING, CONFIG).result == WIN


def test_game_lines_settle_on_the_margin_and_the_total() -> None:
    results = Results(-6.0, 231.0, {})

    def result(market: str, outcome: str, line: float | None) -> str:
        made = bet(market=market, outcome=outcome, line=line)
        return scored(made, {}, results, MARKETS, KIN, NOTHING, CONFIG).result

    assert result("h2h", "away", None) == WIN
    assert result("spreads", "home", 5.5) == LOSS
    assert result("spreads", "home", 6.5) == WIN
    assert result("totals", "over", 231.0) == PUSH


def test_a_side_with_no_price_or_priced_for_scoring_alone_is_no_bet() -> None:
    assert bet_of(DAY, GAME, "pre_tip", edge(status=SCORING_ONLY), CONFIG) is None
    assert bet_of(DAY, GAME, "pre_tip", edge(price=None, best_book_key=None), CONFIG) is None
    assert bet_of(DAY, GAME, "pre_tip", edge(status=NO_EDGE), CONFIG) is not None


def test_the_blend_is_taken_at_the_line_of_the_price() -> None:
    config = CONFIG.model_copy(update={"blend": {"player_points": 0.5}})
    # At the market's own line the blend is of the model's chance and the market's, in log odds.
    same = bet(model=0.6, market_prob=0.5, config=config)
    assert same.blend_prob == pytest.approx(1 / (1 + (0.4 / 0.6) ** 0.5))
    # The best price is a point higher, where the model has the over 8 points less likely. The
    # market's chance is moved by the same 8 points before the two are blended.
    moved = bet(model=0.6, market_prob=0.5, best_line=25.5, best_model_prob=0.52, config=config)
    odds = (0.52 / 0.48 * 0.42 / 0.58) ** 0.5
    assert moved.blend_prob == pytest.approx(odds / (1 + odds))
    # A market with no weight has no blend.
    assert bet(market="player_field_goals", line=8.5, config=config).blend_prob is None
    assert bet().blend_prob is None


def some_bets() -> list[Bet]:
    """Bets of two dates: on the first, a flagged prop that won and beat the close and a held one
    that lost; on the second, a flagged spread that lost and a prop with no edge that pushed."""
    close = close_of(
        row("player_points", "over", 24.5, 0.56),
        row("player_points", "under", 24.5, 0.44),
        row("spreads", "home", -3.5, 0.47),
        row("spreads", "away", 3.5, 0.53),
        row("player_rebounds", "over", 8.0, 0.5),
        row("player_rebounds", "under", 8.0, 0.5),
    )
    results = Results(2.0, 215.0, {PLAYER: player_line([27, 8, 4, 2, 1, 0, 3, 9, 7, 8])})
    later = date(2025, 1, 11)
    made = [
        bet(price=2.0),
        bet(outcome="under", model=0.62, market_prob=0.48, status=LARGE_GAP, price=2.2, cutoff="morning"),
        bet(day=later, market="spreads", outcome="home", line=-3.5, model=0.57, market_prob=0.5, price=1.91),
        bet(day=later, market="player_rebounds", line=8.0, model=0.5, status=NO_EDGE, price=1.87),
    ]
    return [scored(one, close, results, MARKETS, KIN, NOTHING, CONFIG) for one in made]


def test_bets_are_summed_up_as_closing_line_value_and_the_profit_of_one_unit_stakes() -> None:
    table = table_of(some_bets(), MARKETS, BOOKS)

    assert [group for group in (PROPS, GAME_LINES, ALTERNATES) if table.group(group).any()] == [
        PROPS,
        GAME_LINES,
    ]
    everything = summarize(table, resamples=200)
    assert (everything.bets, everything.dates, everything.closes, everything.settled) == (4, 2, 4, 4)
    clvs = [0.56 - 1 / 2.0, 0.44 - 1 / 2.2, 0.47 - 1 / 1.91, 0.5 - 1 / 1.87]
    assert everything.clv == pytest.approx(np.mean(clvs))
    # A win at 2.0, two losses and a push.
    assert everything.roi == pytest.approx((1.0 - 1 - 1 + 0) / 4)
    assert everything.won == pytest.approx(1 / 3)
    flagged = summarize(table, table.word("status", FLAGGED), resamples=200)
    assert flagged.bets == 2 and flagged.clv == pytest.approx(np.mean([clvs[0], clvs[2]]))
    # The first date's flagged bet beat the close and the second's didn't, so resamples of the two
    # dates are above zero when they draw the first date at least as often: three times in four.
    assert flagged.clv_low == pytest.approx(clvs[2]) and flagged.clv_high == pytest.approx(clvs[0])
    assert flagged.clv_above == pytest.approx(0.75, abs=0.08)


def test_one_dates_bets_have_no_range_and_pass_nothing() -> None:
    table = table_of(some_bets()[:2], MARKETS, BOOKS)
    one = summarize(table, resamples=50)

    # Every resample of one date is that date: the range would be a point, and any closing line
    # value above zero would be above it in every resample.
    assert (one.dates, one.clv_dates, one.roi_dates) == (1, 1, 1)
    assert one.clv is not None and one.clv > 0
    assert (one.clv_low, one.clv_high, one.clv_above) == (None, None, None)
    assert (one.roi_low, one.roi_high, one.roi_above) == (None, None, None)
    assert not confirmed(one)
    assert summarize(table, np.zeros(2, dtype=bool)).clv is None
    lines = report_lines(table, "part 1, development")
    assert (
        "  The props: 2 flagged bets with a close on 1 dates, of the 10 dates the test is read on."
        not in lines
    )
    assert (
        "  The props: 1 flagged bets with a close on 1 dates, of the 10 dates the test is read on." in lines
    )


def on_dates(count: int, clv: float, *, closes: bool = True, **how: Any) -> list[Bet]:
    """A flagged bet at even money on each of ``count`` dates from the 10th, which beat the close
    by ``clv`` and won, or with no close and no result."""
    close = close_of(
        row("player_points", "over", 24.5, 0.5 + clv), row("player_points", "under", 24.5, 0.5 - clv)
    )
    results = Results(2.0, 215.0, {PLAYER: player_line([27, 8, 4, 2, 1, 0, 3, 9, 7, 8])})
    return [
        scored(
            bet(day=DAY + timedelta(days=at), price=2.0, **how),
            close if closes else {},
            results if closes else None,
            MARKETS,
            KIN,
            NOTHING,
            CONFIG,
        )
        for at in range(count)
    ]


def test_only_the_dates_with_a_value_are_resampled() -> None:
    # Three dates beat the close by 4 points, two lost to it by 2, and on seven more the props had
    # no close and the games no result yet.
    scored_bets = [*on_dates(3, 0.04), *on_dates(2, -0.02, game_id="0022400501")]
    unscored = [
        replace(one, game_date=one.game_date + timedelta(days=20)) for one in on_dates(7, 0.0, closes=False)
    ]
    with_gaps = summarize(table_of([*scored_bets, *unscored], MARKETS, BOOKS), resamples=500)
    without = summarize(table_of(scored_bets, MARKETS, BOOKS), resamples=500)

    assert (with_gaps.bets, with_gaps.dates, with_gaps.closes, with_gaps.clv_dates) == (12, 10, 5, 3)
    assert (with_gaps.settled, with_gaps.roi_dates) == (5, 3)
    # The seven dates with nothing to resample change nothing: the range and the share above zero
    # are those of the dates that have a close.
    for name in ("clv", "clv_low", "clv_high", "clv_above", "roi", "roi_low", "roi_high", "roi_above"):
        assert getattr(with_gaps, name) == pytest.approx(getattr(without, name)), name
    assert with_gaps.clv is not None and with_gaps.clv_low is not None and with_gaps.clv_high is not None
    assert with_gaps.clv_low < with_gaps.clv < with_gaps.clv_high


def test_the_test_is_read_on_enough_dates_with_a_close() -> None:
    few = summarize(table_of(on_dates(9, 0.03), MARKETS, BOOKS), resamples=200)
    enough = summarize(table_of(on_dates(10, 0.03), MARKETS, BOOKS), resamples=200)

    # Every date beat the close, so every resample is above zero either way.
    assert few.clv_above == enough.clv_above == 1.0
    assert not confirmed(few) and confirmed(enough)
    assert not confirmed(enough, least=11) and confirmed(few, least_dates=9)
    lines = report_lines(table_of(on_dates(10, 0.03), MARKETS, BOOKS), "part 1, development")
    assert "  The props pass: +3.00 on 10 flagged bets, above zero in 100.0% of resamples." in lines
    lines = report_lines(table_of(on_dates(9, 0.03), MARKETS, BOOKS), "part 1, development")
    assert (
        "  The props: 9 flagged bets with a close on 9 dates, of the 10 dates the test is read on." in lines
    )
    lost = report_lines(table_of(on_dates(10, -0.03), MARKETS, BOOKS), "part 1, development")
    assert "  The props don't pass: -3.00 on 10 flagged bets, above zero in 0.0% of resamples." in lost


def test_a_table_of_bets_is_the_same_read_back_from_its_rows() -> None:
    table = table_of(some_bets(), MARKETS, BOOKS)
    rows = table.rows()

    assert list(rows["market_key"]) == ["player_points", "player_points", "spreads", "player_rebounds"]
    assert list(rows["status"]) == [FLAGGED, LARGE_GAP, FLAGGED, NO_EDGE]
    assert list(rows["result"]) == [WIN, LOSS, LOSS, PUSH]
    assert rows["profit"].tolist() == [1.0, -1.0, -1.0, 0.0]
    back = table_from_rows(rows, MARKETS, BOOKS)
    assert back.market_keys == table.market_keys and back.groups == table.groups
    for name, column in table.columns.items():
        assert np.array_equal(back.columns[name], column, equal_nan=column.dtype.kind == "f"), name
    assert len(joined([table, back])) == 8
    assert len(table.where(table.word("cutoff", "morning"))) == 1


def test_the_ways_of_choosing_bets_each_pick_their_own() -> None:
    config = CONFIG.model_copy(update={"blend": {"player_points": 0.5, "player_rebounds": 0.5}})
    made = [
        # Flagged by the model, and the blend is above the 50 percent break-even too, by 5 points.
        bet(model=0.6, market_prob=0.5, price=2.0, config=config),
        # Held as a large gap: a candidate and not flagged. The blend is 4.1 points above.
        bet(model=0.7, market_prob=0.48, price=2.1, status=LARGE_GAP, config=config),
        # No edge for the model, though the price is off the market and the model is on its side.
        bet(market="player_rebounds", line=8.5, model=0.5, market_prob=0.44, price=2.2, status=NO_EDGE,
            is_off_market=True, config=config),
        # A thin market: its chance is no market to blend with.
        bet(model=0.6, market_prob=0.5, price=2.0, status=THIN_MARKET, is_thin=True, config=config),
        # A market with no blend weight.
        bet(market="totals", line=220.5, model=0.56, market_prob=0.5, price=1.95, is_off_market=True),
    ]  # fmt: skip
    table = table_of(made, MARKETS, BOOKS)

    def chosen(rule: str) -> list[int]:
        return np.flatnonzero(RULES[rule](table)).tolist()

    assert chosen("flagged") == [0, 4]
    assert chosen("candidates") == [0, 1, 3, 4]
    assert chosen("blend_above_break_even") == [0, 1, 2]
    assert chosen("blend_by_3") == [0, 1]
    # The large gap is over each margin too, and is left out where its hold is kept.
    assert chosen("blend_by_3_unheld") == [0]
    assert chosen("blend_by_1_unheld") == [0, 2]
    assert chosen("off_market_model_agrees") == [2, 4]
    assert chosen("off_market_flagged") == [4]
    assert chosen("flagged_on_market") == [0]


def test_an_off_market_price_counts_only_where_there_is_a_market_to_be_off() -> None:
    def off(**how: Any) -> Bet:
        return bet(model=0.56, market_prob=0.44, price=2.2, status=NO_EDGE, is_off_market=True, **how)

    # A thin market's chance is one or two books', a one-sided one's still has the vig in, and a
    # pre-tip run without its starters is held: the blend rules leave all three out, and so does this.
    made = [off(), off(is_thin=True), off(is_one_sided=True), off(starters_unconfirmed=True)]
    table = table_of(made, MARKETS, BOOKS)

    assert np.flatnonzero(RULES["off_market_model_agrees"](table)).tolist() == [0]


def test_bets_are_scored_by_rule_cutoff_group_status_and_market_and_stale_runs_apart() -> None:
    bets = some_bets()
    stale = scored(bet(stale=True, price=2.0), {}, None, MARKETS, KIN, NOTHING, CONFIG)
    table = table_of([*bets, stale], MARKETS, BOOKS)
    found = {name: int(mask.sum()) for name, mask in segments(table)}

    assert found["rule=flagged"] == 2
    assert found["rule=flagged|group=props"] == 1 and found["rule=flagged|group=game_lines"] == 1
    assert found["rule=flagged|cutoff=pre_tip|group=props"] == 1
    assert found["rule=candidates"] == 3
    assert found["cutoff=morning|status=large_gap"] == 1
    assert found["cutoff=morning|group=props|status=large_gap"] == 1
    assert found["cutoff=pre_tip|status=no_edge"] == 1
    assert found["cutoff=pre_tip|market=player_points|status=flagged"] == 1
    assert found["cutoff=pre_tip|market=player_points"] == 1
    # The stale run's flagged bet is in no other segment.
    assert found["stale"] == 1 and found["stale|rule=flagged"] == 1
    assert "cutoff=afternoon|status=flagged" not in found

    scores = {(score.segment, score.metric): score for score in scores_of(table, resamples=100)}
    clv = scores["rule=flagged|group=props", "clv"]
    assert clv.value == pytest.approx(0.06) and clv.n == 1
    # One bet on one date has no range, and no share of resamples above zero is written for it.
    assert (clv.low, clv.high) == (None, None)
    assert scores["rule=flagged|group=props", "clv_dates"].value == 1.0
    assert ("rule=flagged|group=props", "clv_above_zero") not in scores
    assert scores["rule=flagged", "clv_dates"].value == 2.0
    assert ("rule=flagged", "clv_above_zero") in scores
    # The share won is of the bets that didn't push: every bet on the points market at the
    # pre-tip run is the one that won, and of the four bets in all, one pushed.
    assert scores["cutoff=pre_tip|market=player_rebounds", "roi"].n == 1
    assert ("cutoff=pre_tip|market=player_rebounds", "win_rate") not in scores
    won = scores["rule=candidates", "win_rate"]
    assert won.value == pytest.approx(1 / 3) and won.n == 3
    assert scores["rule=flagged|group=props", "roi"].value == pytest.approx(1.0)
    assert scores["rule=flagged|group=game_lines", "win_rate"].value == 0.0
    assert scores["rule=flagged", "model_edge"].value == pytest.approx(np.mean([0.6 - 0.5, 0.57 - 1 / 1.91]))
    # The stale bet has no close and no result, so it has only the model's edge.
    assert ("stale", "clv") not in scores and ("stale", "model_edge") in scores


def test_the_alternate_lines_of_a_statistic_are_its_kin() -> None:
    assert KIN["player_points"] == ("player_points", "player_points_alternate")
    assert KIN["player_points_alternate"] == ("player_points", "player_points_alternate")
    assert KIN["totals"] == ("totals",)
    assert KIN["spreads"] == ("spreads",)
