"""The checks on every pricing: rules that hold whatever the model says, so a failure is a bug.

The design is in the Pricer tab, under "Checks on every pricing". A pricing that fails a check is
logged and its rows are not written (``swish.pricer.price``).

- **Shares:** every line's win, push and loss shares sum to one, and one side's win share is the
  other side's loss share. No share and no summary is NaN or infinite.
- **Order:** a side's win share never rises as its line gets harder.
- **Agreement:** the home moneyline's chance is the share of games with a positive home margin, and
  the mean margin is the difference of the two teams' mean points.
- **Market:** the no-vig probabilities of each book's two sides sum to one.
- **Summaries:** the percentiles are in order, and from stage 2 on each team's mean points are the
  sum of its players' mean points weighted by their chance of playing. Stage 1 draws each player's
  line by himself, so its lines don't add up to its scores.
"""

import itertools
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from swish.pricer.consensus import Quote
from swish.pricer.model import Model
from swish.pricer.settle import Market
from swish.pricer.summarize import FULL_GAME, LinePrice, Projection

__all__ = ["PricingCheck", "check_market", "check_projections", "check_shares", "failed"]

_TOLERANCE = 1e-9
# Whether a side gets harder as its line rises: an over does, and an under and both sides of a
# spread, each written from its own team, get harder as their lines fall.
_HARDER_UP = {"over": True, "under": False, "home": False, "away": False}


@dataclass(frozen=True)
class PricingCheck:
    """One check: its name, and what broke it, empty when it passed."""

    name: str
    broken: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.broken


def failed(checks: Sequence[PricingCheck]) -> list[PricingCheck]:
    return [one for one in checks if not one.passed]


def _finite(*values: float | None) -> bool:
    return all(value is None or math.isfinite(value) for value in values)


def check_shares(lines: Sequence[LinePrice], markets: Mapping[str, Market]) -> list[PricingCheck]:
    """The shares of the priced lines: they sum to one, the two sides mirror, and they are in order."""
    sums, mirrors, order = [], [], []
    by_side: dict[tuple[str, int | None, str], list[LinePrice]] = defaultdict(list)
    at: dict[tuple[str, int | None, str, float | None], LinePrice] = {}
    for one in lines:
        shares = one.shares
        if shares.games and not math.isclose(shares.win + shares.push + shares.loss, 1.0, abs_tol=_TOLERANCE):
            sums.append(f"{one.market_key} {one.player_id} {one.outcome} {one.line}")
        if not _finite(shares.win, shares.push):
            sums.append(f"{one.market_key} {one.player_id} {one.outcome} {one.line} is not a number")
        by_side[one.market_key, one.player_id, one.outcome].append(one)
        at[one.market_key, one.player_id, one.outcome, one.line] = one
    pairs = {"home": "away", "over": "under", "yes": "no"}
    for (market_key, player_id, outcome, line), one in at.items():
        other_side = pairs.get(outcome)
        if other_side is None:
            continue
        market = markets.get(market_key)
        other_line = (
            -line if (line is not None and market is not None and market.settle_rule == "spread") else line
        )
        other = at.get((market_key, player_id, other_side, other_line))
        if other is not None and (other.shares.wins, other.shares.pushes) != (
            one.shares.losses,
            one.shares.pushes,
        ):
            mirrors.append(f"{market_key} {player_id} {outcome} {line}")
    for (market_key, player_id, outcome), held in by_side.items():
        priced = sorted((one for one in held if one.line is not None), key=lambda one: one.line or 0.0)
        if len(priced) < 2 or outcome not in _HARDER_UP:
            continue
        wins = np.array([one.shares.win for one in priced])
        steps = np.diff(wins) if _HARDER_UP[outcome] else -np.diff(wins)
        if (steps > _TOLERANCE).any():
            order.append(f"{market_key} {player_id} {outcome}")
    return [
        PricingCheck("shares sum to one", tuple(sums)),
        PricingCheck("sides mirror", tuple(mirrors)),
        PricingCheck("order", tuple(order)),
    ]


def check_projections(model: Model, rows: Sequence[Projection]) -> list[PricingCheck]:
    """The summaries: in order, finite, agreeing with the moneyline, and adding up from stage 2."""
    sims = model.sims
    ordered, finite, agreement, adding = [], [], [], []
    for row in rows:
        summary = row.summary
        cuts = [summary.p10, summary.p25, summary.p50, summary.p75, summary.p90]
        values = [summary.mean, summary.sd, *cuts, row.p_plays]
        if not _finite(*values):
            finite.append(f"{row.entity_type} {row.entity_id} {row.stat_name} {row.period}")
        held = [cut for cut in cuts if cut is not None]
        if any(later < earlier - _TOLERANCE for earlier, later in itertools.pairwise(held)):
            ordered.append(f"{row.entity_type} {row.entity_id} {row.stat_name} {row.period}")
    full = {(row.entity_type, row.entity_id, row.stat_name): row for row in rows if row.period == FULL_GAME}
    home_id, away_id = (str(team_id) for team_id in sims.roster.team_ids)
    margin = full.get(("game", sims.game_id, "margin"))
    home, away = full.get(("team", home_id, "points")), full.get(("team", away_id, "points"))
    if (
        margin is not None
        and home is not None
        and away is not None
        and not math.isclose(margin.summary.mean, home.summary.mean - away.summary.mean, abs_tol=1e-6)
    ):
        agreement.append("the mean margin isn't the difference of the mean points")
    won = full.get(("team", home_id, "win"))
    if won is not None and not math.isclose(
        won.summary.mean, float(np.mean(sims.margin > 0)), abs_tol=_TOLERANCE
    ):
        agreement.append("the home team's chance of winning isn't the share of positive margins")
    if sims.stage >= 2:
        for team_id in (home_id, away_id):
            team = full.get(("team", team_id, "points"))
            players = [
                row
                for row in rows
                if row.entity_type == "player"
                and row.stat_name == "points"
                and row.period == FULL_GAME
                and model.places[int(row.entity_id)][0] == sims.roster.team_ids.index(int(team_id))
            ]
            weighted = math.fsum(row.summary.mean * (row.p_plays or 0.0) for row in players)
            if team is not None and not math.isclose(weighted, team.summary.mean, rel_tol=1e-6, abs_tol=1e-6):
                adding.append(f"team {team_id}: players {weighted:.4f}, team {team.summary.mean:.4f}")
    return [
        PricingCheck("percentiles in order", tuple(ordered)),
        PricingCheck("summaries are numbers", tuple(finite)),
        PricingCheck("moneyline and margin agree", tuple(agreement)),
        PricingCheck("players add up to the team", tuple(adding)),
    ]


def check_market(quotes: Sequence[Quote]) -> list[PricingCheck]:
    """Each book's two no-vig probabilities sum to one, both ways."""
    broken = [
        f"{quote.book_key} {quote.market_key} {quote.player_id} {quote.line}"
        for quote in quotes
        if quote.two_sided
        and not (
            math.isclose(math.fsum(quote.fair.values()), 1.0, abs_tol=1e-9)
            and math.isclose(math.fsum(quote.power.values()), 1.0, abs_tol=1e-6)
        )
    ]
    return [PricingCheck("no-vig probabilities sum to one", tuple(broken))]
