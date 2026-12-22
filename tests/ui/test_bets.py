"""A bet in words, and which of the bets are at the user's own books."""

import csv
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from swish.common.settings import LocalSettings, UiSettings
from swish.ui import bets
from swish.ui.queries import BookPrice, Posted, PricedBet
from tests.collectors.helpers import SETTINGS

NOON = datetime(2025, 11, 19, 17, tzinfo=UTC)
OVER = PricedBet(
    run_id="r", game_id="g", game="BOS at NYK", home="NYK", away="BOS", tip_at=NOON, snapshot_id=1,
    snapshot_at=NOON, market_key="player_points", scope="player", stat_name="points",
    collect_group="props_standard", market="Points, over or under", player_id=1628369,
    player="Jayson Tatum", outcome="over", line=26.5, model_prob=0.55, market_prob=0.5, edge=0.05,
    blend_prob=0.53, best_line=26.5, best_price=1.95, book_key="draftkings", book="DraftKings",
    best_model_prob=0.55, best_blend_prob=0.53, prob_se=0.01, ev=0.07, blend_ev=0.03, is_off_market=False,
    status="flagged", n_books=6,
)  # fmt: skip
SPREAD = replace(
    OVER, market_key="spreads", scope="game", stat_name="margin", player_id=None, player=None,
    outcome="home", line=-4.5, best_line=-4.0, best_price=2.0, book_key="fanduel", book="FanDuel",
)  # fmt: skip
WINNER = replace(SPREAD, market_key="h2h", outcome="away", line=None, best_line=None)
TOTAL = replace(
    SPREAD, market_key="totals", stat_name="total_points", outcome="under", line=221.0, best_line=221.5
)
DOUBLE = replace(OVER, stat_name="double_double", outcome="yes", line=None, best_line=None)


def test_a_bet_is_named_as_a_person_would() -> None:
    assert [bets.name(bet) for bet in (OVER, SPREAD, WINNER, TOTAL, DOUBLE)] == [
        "Jayson Tatum over 26.5 points", "NYK -4.5", "BOS to win", "Under 221.0 total points",
        "Jayson Tatum double-double: yes",
    ]  # fmt: skip
    # A sum is written as the books write it, since its words in full don't fit a table.
    sums = replace(OVER, stat_name="points_rebounds_assists", line=38.5)
    assert bets.name(sums) == "Jayson Tatum over 38.5 pts+reb+ast"


def test_a_price_has_its_line_where_that_is_not_the_markets() -> None:
    assert bets.price(OVER) == "DraftKings -105"
    assert bets.price(SPREAD) == "FanDuel +100 at -4.0" and bets.price(TOTAL) == "FanDuel +100 at 221.5"
    assert bets.price(WINNER) == "FanDuel +100"
    assert bets.price(replace(OVER, best_price=None, book=None, book_key=None, best_line=None)) == ""


def test_a_bets_value_is_by_the_blend_and_before_there_was_one_by_the_model() -> None:
    assert bets.value(OVER) == 0.03 and bets.value(replace(OVER, blend_ev=None)) == 0.07


def test_the_bet_worth_the_most_may_be_one_at_break_even() -> None:
    even, losing = replace(OVER, blend_ev=0.0), replace(OVER, outcome="under", blend_ev=-0.05)
    unpriced = replace(OVER, blend_ev=None, ev=None, best_price=None, best_line=None)
    for listed in ([even, losing, unpriced], [unpriced, losing, even]):
        assert bets.worth_most(listed) == even
    assert bets.worth_most([unpriced, losing]) == losing and bets.worth_most([OVER, even]) == OVER
    assert bets.worth_most([unpriced]) == unpriced and bets.worth_most([]) is None


def test_my_books_are_the_settings_files_or_the_two_there_are_accounts_with() -> None:
    def of(books: list[str] | None) -> tuple[str, ...]:
        local = LocalSettings(ui=UiSettings(my_books=books))
        return bets.my_books(SETTINGS.model_copy(update={"local": local}))

    assert of(None) == ("draftkings", "fanduel") and of(["betmgm"]) == ("betmgm",)
    # An empty list is every bettable book.
    assert of([]) == () and bets.best_at([OVER, SPREAD], {}, of([])) == [OVER, SPREAD]


def test_a_best_price_that_two_books_have_is_at_either_of_them() -> None:
    """The pricer names the first by its letters, and the user may bet at the other."""
    posted: Posted = {
        OVER.key: (
            BookPrice("betmgm", "BetMGM", 26.5, 1.95), BookPrice("fanduel", "FanDuel", 26.5, 1.95),
            BookPrice("betrivers", "BetRivers", 26.5, 1.87), BookPrice("draftkings", "DraftKings", 27.5, 2.1),
        ),
    }  # fmt: skip
    named = replace(OVER, book_key="betmgm", book="BetMGM")
    assert named.key == OVER.key
    assert bets.best_at([named, SPREAD], posted, ["fanduel"]) == [named]
    assert bets.best_at([named], posted, ["betrivers", "draftkings"]) == []
    assert bets.price(named, posted, ["fanduel"]) == "FanDuel -105"
    # With no book of the user's at that price, it is the one the pricer names.
    assert bets.price(named, posted, ["draftkings"]) == bets.price(named) == "BetMGM -105"


def test_what_my_books_post_is_the_easiest_line_of_theirs() -> None:
    posted: Posted = {
        OVER.key: (
            BookPrice("betmgm", "BetMGM", 25.5, 1.8), BookPrice("fanduel", "FanDuel", 26.5, 1.91),
            BookPrice("draftkings", "DraftKings", 27.5, 2.1),
        ),
    }  # fmt: skip
    mine = bets.at_books(OVER, posted, ["draftkings", "fanduel"])
    assert mine is not None and bets.price_at(OVER, mine) == "FanDuel -110"
    other = bets.at_books(OVER, posted, ["draftkings"])
    assert other is not None and bets.price_at(OVER, other) == "DraftKings +110 at 27.5"
    assert (
        bets.at_books(OVER, posted, ["espnbet"]) is None and bets.at_books(SPREAD, posted, ["betmgm"]) is None
    )


def test_every_judgment_of_the_pricers_has_words() -> None:
    seeds = (Path(__file__).parents[2] / "database/seeds/ref.codes.csv").read_text().splitlines()
    codes = [row["code"] for row in csv.DictReader(seeds) if row["code_type"] == "edge_status"]
    assert list(bets.STATUS) == codes
