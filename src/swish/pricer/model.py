"""The model's side of every market: a run's simulated games, read through the settle rules.

``Model`` holds one run's simulated games and answers, for any market, player, side and line, how
many simulated games that side wins, pushes and loses (``swish.pricer.settle``). It counts each
number once and keeps it sorted, so pricing another line, or the same run against another
snapshot, costs a binary search. Comparing with the market (``swish.pricer.compare``) asks only for
``shares``, so a test can stand the market in for the model.
"""

from typing import Protocol

import numpy as np

from swish.pricer.milestones import CATEGORIES, milestones_of
from swish.pricer.settle import ABOVE, BELOW, Distribution, Market, Shares, fair_line
from swish.pricer.stats import counted, entered
from swish.simulator.output import Simulations

__all__ = ["MARGIN", "MILESTONES", "TOTAL", "Model", "Priced", "side_of"]

MARGIN, TOTAL = "margin", "total_points"
MILESTONES = ("double_double", "triple_double")
# Which way each outcome of a two-sided rule wins.
_SIDES = {"home": ABOVE, "away": BELOW, "over": ABOVE, "under": BELOW, "yes": ABOVE, "no": BELOW}


class Priced(Protocol):
    """What the comparison asks of the model."""

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        """The shares of one side of one line, or None where the model can't price it."""
        ...


def side_of(market: Market, outcome: str, line: float | None) -> tuple[str, float]:
    """Which way a side wins, and the line on the settled number. A spread's line is from the side
    of the outcome's team, and its number the home margin, so the home side at -4.5 wins when the
    margin is above 4.5 and the away side at +4.5 when it is below 4.5."""
    side = _SIDES[outcome]
    if market.settle_rule == "moneyline":
        return side, 0.0
    if market.settle_rule == "player_yes_no":
        return side, 0.5
    if line is None:
        raise ValueError(f"A {market.market_key} price needs a line.")
    if market.settle_rule == "spread" and outcome == "home":
        return side, -line
    return side, line


class Model:
    """One run's simulated games, as the settle rules read them."""

    def __init__(self, sims: Simulations) -> None:
        self.sims = sims
        self.stage = sims.stage
        self.places = {
            int(player_id): (team, place)
            for team in range(2)
            for place, player_id in enumerate(sims.roster.player_ids[team])
            if player_id
        }
        self.played = entered(sims)
        self._distributions: dict[tuple[str, int | None], Distribution | None] = {}
        self._milestones: tuple[np.ndarray, np.ndarray] | None = None

    @property
    def gives_milestones(self) -> bool:
        """Whether these games have the five counts a double-double is made of, together in one game.
        Stage 1 draws each statistic by itself, so it prices none."""
        return self.stage >= 2 and all(name in self.sims.stats for names in CATEGORIES for name in names)

    def milestone(self, name: str) -> np.ndarray:
        """By game, team and place: whether each player reached a double-double or a triple-double."""
        if self._milestones is None:
            self._milestones = milestones_of(self.sims)
        return self._milestones[MILESTONES.index(name)]

    def distribution(self, market: Market, player_id: int | None = None) -> Distribution | None:
        """The number a market settles on in every simulated game it is settled in, or None where
        these games don't have it. A player's is over the games he took the floor in."""
        key = (market.stat_name, player_id if market.is_player else None)
        if key not in self._distributions:
            self._distributions[key] = self._counted(market, player_id)
        return self._distributions[key]

    def _counted(self, market: Market, player_id: int | None) -> Distribution | None:
        if not market.is_priced or market.period != "full_game":
            return None
        if not market.is_player:
            if market.stat_name == MARGIN:
                return Distribution(self.sims.margin)
            if market.stat_name == TOTAL:
                return Distribution(self.sims.total)
            return None
        if player_id is None or player_id not in self.places:
            return None
        team, place = self.places[player_id]
        played = self.played[:, team, place]
        if market.stat_name in MILESTONES:
            if not self.gives_milestones:
                return None
            reached = self.milestone(market.stat_name)[:, team, place]
            return Distribution(reached[played].astype(float)) if played.any() else None
        found = counted(self.sims, market.stat_name)
        if found is None:
            return None
        kept = played & found.known[:, team, place]
        return Distribution(found.values[kept, team, place]) if kept.any() else None

    def shares(
        self, market: Market, player_id: int | None, outcome: str, line: float | None
    ) -> Shares | None:
        if outcome not in _SIDES:
            return None
        distribution = self.distribution(market, player_id)
        if distribution is None:
            return None
        side, at = side_of(market, outcome, line)
        return distribution.shares(at, side)

    def fair(self, market: Market, player_id: int | None = None) -> float | None:
        """The model's fair line for the market's first side (home or over): the half point at which
        each side is closest to an even chance. None for a market without a line."""
        if market.settle_rule in ("moneyline", "player_yes_no"):
            return None
        distribution = self.distribution(market, player_id)
        if distribution is None:
            return None
        line = fair_line(distribution)
        if line is None:
            return None
        return -line + 0.0 if market.settle_rule == "spread" else line
