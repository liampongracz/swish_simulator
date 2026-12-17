"""The settle rules: each side of a line marked a win, a push or a loss in every simulated game.

The design is in the Pricer tab, under "From simulated games to probabilities" and "Player props".
What was chosen is in docs/decisions/2026-12-16-the-pricer.md.

The model's probability is a count and nothing is fitted or smoothed: the share of simulated games
in which a side wins. A side is always "the value is above the line" or "below it" on one number of
each simulated game, so every rule is a ``Distribution``, that number sorted once, read at any line:

| Rule | The number | A side wins when |
| --- | --- | --- |
| moneyline | home margin | home: above 0, away: below 0 |
| spread | home margin | home at line L: above -L, away at L: below L |
| total | both teams' points | over: above the line, under: below |
| player_over_under | the player's statistic, over the games he took the floor in | the same |
| player_yes_no | 1 where he reached it, over the games he took the floor in | yes: above 0.5 |

A value on the line is a push. Overtime is played out, so a moneyline never pushes, and a half-point
line never does either. Sorting once and reading each line by binary search is what makes a whole
slate of lines cost a few milliseconds.
"""

import math
from dataclasses import dataclass

import numpy as np

__all__ = [
    "ABOVE",
    "BELOW",
    "Distribution",
    "Market",
    "Shares",
    "american_of",
    "fair_line",
]

ABOVE, BELOW = "above", "below"


@dataclass(frozen=True)
class Market:
    """One row of market.markets: what a market settles on and how."""

    market_key: str
    scope: str
    period: str
    stat_name: str
    settle_rule: str
    collect_group: str

    @property
    def is_player(self) -> bool:
        return self.scope == "player"

    @property
    def is_alternate(self) -> bool:
        return self.collect_group == "props_alternate"

    @property
    def is_priced(self) -> bool:
        """The first-quarter and first-basket markets are stored and not priced."""
        return self.collect_group != "props_first"


@dataclass(frozen=True)
class Shares:
    """One side of one line: how many simulated games it wins, pushes and loses."""

    wins: int
    pushes: int
    losses: int

    @property
    def games(self) -> int:
        return self.wins + self.pushes + self.losses

    @property
    def win(self) -> float:
        """The win share, over every game."""
        return self.wins / self.games if self.games else 0.0

    @property
    def push(self) -> float:
        return self.pushes / self.games if self.games else 0.0

    @property
    def loss(self) -> float:
        return self.losses / self.games if self.games else 0.0

    @property
    def decided(self) -> int:
        """The games that didn't push."""
        return self.wins + self.losses

    @property
    def no_push(self) -> float | None:
        """The chance of a win given no push, which is what a price is compared with: a push refunds
        the stake. None where every game pushed."""
        return self.wins / self.decided if self.decided else None

    @property
    def sampling_error(self) -> float | None:
        """The binomial standard error of ``no_push``, from the games that didn't push."""
        chance = self.no_push
        if chance is None:
            return None
        return math.sqrt(chance * (1 - chance) / self.decided)

    @property
    def fair_decimal(self) -> float | None:
        """The decimal price at which a bet on this side breaks even: one plus the loss share over the
        win share. None where it never wins."""
        return 1 + self.losses / self.wins if self.wins else None

    @property
    def fair_american(self) -> int | None:
        """The fair price in American odds. None where the side never wins, and where it never
        loses: a sure thing has no price."""
        decimal = self.fair_decimal
        return None if decimal is None or not self.losses else american_of(decimal)

    def ev(self, price_decimal: float) -> float:
        """The expected profit of one unit staked at a decimal price: the win share times the profit,
        less the loss share. A push returns the stake."""
        return self.win * (price_decimal - 1) - self.loss

    def mirrored(self) -> "Shares":
        """The other side of the same line."""
        return Shares(self.losses, self.pushes, self.wins)


def american_of(decimal: float) -> int:
    """A decimal price in American odds, rounded to the whole number. Even money is +100.

    Raises ValueError for a price of 1 or less, which has none."""
    if decimal <= 1:
        raise ValueError(f"A decimal price of {decimal} has no American odds.")
    if decimal >= 2:
        return round((decimal - 1) * 100)
    return round(-100 / (decimal - 1))


class Distribution:
    """One number of each simulated game, sorted, read at any line."""

    def __init__(self, values: np.ndarray) -> None:
        self.values = np.sort(np.asarray(values, dtype=float).reshape(-1))

    @property
    def games(self) -> int:
        return int(self.values.size)

    def shares(self, line: float, side: str) -> Shares:
        """The shares of the side that wins when the number is ``side`` the line: ABOVE or BELOW."""
        below = int(np.searchsorted(self.values, line, side="left"))
        not_above = int(np.searchsorted(self.values, line, side="right"))
        above = self.games - not_above
        on = not_above - below
        return Shares(above, on, below) if side == ABOVE else Shares(below, on, above)

    def shares_at(self, lines: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """For many lines at once, the counts above, on and below each."""
        lines = np.asarray(lines, dtype=float)
        below = np.searchsorted(self.values, lines, side="left")
        not_above = np.searchsorted(self.values, lines, side="right")
        return self.games - not_above, not_above - below, below

    def mean(self) -> float:
        return float(self.values.mean()) if self.games else math.nan


def fair_line(distribution: Distribution) -> float | None:
    """The half-point line at which "above" is closest to an even chance. A tie goes to the lower
    line. A number never below zero, as a count, has no line below a half, so a player who never
    makes a three has a line of 0.5. None for no games."""
    if not distribution.games:
        return None
    low, high = math.floor(distribution.values[0]), math.ceil(distribution.values[-1])
    lines = np.arange(low - 0.5, high + 1.0, 1.0)
    if distribution.values[0] >= 0:
        lines = lines[lines >= 0.5]
    above, _, below = distribution.shares_at(lines)
    chance = above / np.maximum(above + below, 1)
    return float(lines[int(np.argmin(np.abs(chance - 0.5)))])
