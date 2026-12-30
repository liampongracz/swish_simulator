"""How the pages name a bet and its price, and which sportsbooks are the user's own.

The Slate, Game and Edges pages list the same bets, so they are written one way here. Nothing is worked
out: every chance, edge and expected profit is the one the pricer stored.
"""

from collections.abc import Iterable, Sequence
from typing import Protocol

from swish.common import Settings
from swish.ui import format
from swish.ui.queries import BookPrice, Posted, PricedBet

# The books the UI starts with where ``[ui] my_books`` isn't set in the outside settings file.
DEFAULT_BOOKS = ("draftkings", "fanduel")

# How the pricer judged a bet, as a status column has it.
STATUS = {
    "flagged": "Flagged",
    "no_edge": "No edge",
    "thin_market": "Thin market",
    "starters_unconfirmed": "Starters unconfirmed",
    "market_moved": "Market moved",
    "large_gap": "Large gap",
    "one_sided": "One-sided",
    "scoring_only": "Scoring only",
}


# The sums as the books write them. A bet is named in a table's cell, where the words in full don't fit.
_SUMS = {
    "points_rebounds_assists": "pts+reb+ast",
    "points_rebounds": "pts+reb",
    "points_assists": "pts+ast",
    "rebounds_assists": "reb+ast",
    "blocks_steals": "blk+stl",
}


class Named(Protocol):
    """What it takes to name one side of a market: a stored bet has it, and so has a leg of a parlay."""

    @property
    def home(self) -> str: ...
    @property
    def away(self) -> str: ...
    @property
    def stat_name(self) -> str | None: ...
    @property
    def player(self) -> str | None: ...
    @property
    def outcome(self) -> str: ...
    @property
    def line(self) -> float | None: ...


def my_books(settings: Settings) -> tuple[str, ...]:
    """The user's sportsbooks, by their keys. None at all means every bettable book."""
    chosen = settings.local.ui.my_books
    return DEFAULT_BOOKS if chosen is None else tuple(chosen)


def at_books(bet: PricedBet, posted: Posted, books: Sequence[str]) -> BookPrice | None:
    """What some books post for a bet: the easiest line, and the best price at it. None where none of them
    posts one."""
    return next((one for one in posted.get(bet.key, ()) if one.book_key in books), None)


def best_book(bet: PricedBet, posted: Posted, books: Sequence[str]) -> BookPrice | None:
    """Which of some books has the bet's best price. Books often post the same line and price, and the
    pricer names the first of them by its letters, so any of them that posts the same counts."""
    return next(
        (
            one
            for one in posted.get(bet.key, ())
            if one.book_key in books and (one.line, one.price) == (bet.best_line, bet.best_price)
        ),
        None,
    )


def best_at(bets: Iterable[PricedBet], posted: Posted, books: Sequence[str]) -> list[PricedBet]:
    """The bets whose best price is at one of some books. With no books it is every bet."""
    return [bet for bet in bets if not books or best_book(bet, posted, books) is not None]


def side(bet: Named, line: float | None) -> str:
    """The side of a bet at a line: ``over 26.5``, ``NYK -4.5``, ``NYK to win`` or ``yes``."""
    if bet.outcome in ("home", "away"):
        team = bet.home if bet.outcome == "home" else bet.away
        return f"{team} to win" if line is None else f"{team} {format.line(line, signed=True)}"
    return bet.outcome if line is None else f"{bet.outcome} {format.line(line)}"


def name(bet: Named) -> str:
    """A bet in full at the market's line: ``Jayson Tatum over 26.5 points``, ``NYK -4.5`` or
    ``Over 221.5 total points``."""
    said = side(bet, bet.line)
    if bet.player is not None:
        stat = _SUMS.get(bet.stat_name or "") or format.stat(bet.stat_name or "").lower()
        return f"{bet.player} {stat}: {said}" if bet.line is None else f"{bet.player} {said} {stat}"
    return said if bet.outcome in ("home", "away") else f"{said.capitalize()} {format.words(bet.stat_name)}"


def price_at(bet: PricedBet, one: BookPrice) -> str:
    """One book's price on a bet, with its line where that isn't the market's: ``DraftKings -105`` or
    ``FanDuel +100 at 27.5``."""
    line = "" if one.line == bet.line else f" at {side(bet, one.line).split()[-1]}"
    return f"{one.book} {format.american(one.price)}{line}"


def price(bet: PricedBet, posted: Posted | None = None, books: Sequence[str] = ()) -> str:
    """The best price and where it is: at one of some books where one of them has it, and else at the book
    the pricer names. Nothing for a bet no bettable book takes."""
    if bet.best_price is None:
        return ""
    mine = None if posted is None else best_book(bet, posted, books)
    named = BookPrice(bet.book_key or "", bet.book or bet.book_key or "", bet.best_line, bet.best_price)
    return price_at(bet, mine or named)


def value(bet: PricedBet) -> float | None:
    """The expected profit on one unit staked at the best price: by the blend, which the flag stands on,
    or by the model alone for a bet priced before the blend's was kept."""
    return bet.ev if bet.blend_ev is None else bet.blend_ev


def worth_most(bets: Iterable[PricedBet]) -> PricedBet | None:
    """The bet with the highest expected profit. One at break even comes before one that loses, and one
    with no value comes last."""

    def worth(bet: PricedBet) -> float:
        found = value(bet)
        return float("-inf") if found is None else found

    return max(bets, key=worth, default=None)
