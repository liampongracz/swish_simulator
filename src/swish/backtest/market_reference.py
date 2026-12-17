"""Which closing market probability is the reference: build step P5 of the pricer.

The design is in the Pricer tab, under "Build steps and tests": "Each version of the closing market
probability is scored by log loss against results on the development seasons, and the best becomes
the reference." Two choices are scored, on the moneylines, spreads and totals of each finished
regular season game with a closing snapshot of game lines taken within 10 minutes of the start:

- **The vig method** of the moneylines (``swish.pricer.consensus``): in proportion, which leaves
  a favorite's chance where the books' prices put it beside the longshot's, or by the power method,
  which takes more of the vig off the longshot. The design asks for a look at heavy favorites
  especially, so the moneylines are also shown by the favorite's chance. Spreads and totals sit near
  even, where the two methods agree, and the pricer reads them in proportion only.
- **The sharp book's weight** (Pinnacle, ``is_sharp`` in market.books): counted once or twice in
  the median across books, on each market.

Each version reads the books' own prices of the closing snapshot again, as ``swish pricer
consensus`` does with the settings changed, so it needs market.odds and not market.consensus. Lines
of one night move together, so the comparisons resample whole dates (``swish.backtest.draws``).
What was chosen is in docs/decisions/2026-12-16-the-pricer.md.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

import duckdb

from swish.backtest import queries
from swish.backtest.draws import Draw
from swish.backtest.errors import BacktestError
from swish.backtest.walk import HOLDOUT_SEASON
from swish.common import PricerSettings
from swish.pricer.blend import log_loss
from swish.pricer.consensus import DropReport, first_side, read_market
from swish.pricer.model import MARGIN, TOTAL, side_of
from swish.pricer.settle import ABOVE
from swish.pricer.store import market_data, read_odds

__all__ = [
    "FAVORITE_BANDS",
    "GAME_LINES",
    "PAIRS",
    "POWER",
    "PROPORTIONAL",
    "VARIANTS",
    "MarketReference",
    "Variant",
    "favorites",
    "walk_market_reference",
]

PROPORTIONAL, POWER = "proportional", "power"
GAME_LINES = ("h2h", "spreads", "totals")
# The bands of the moneyline favorite's chance, in proportion, that the methods are shown by.
FAVORITE_BANDS = (0.5, 0.6, 0.7, 0.8, 0.9)
# How many closing snapshots are read at a time.
_BATCH = 200


@dataclass(frozen=True)
class Variant:
    """One version of the closing market probability."""

    vig_method: str
    sharp_weight: float

    @property
    def name(self) -> str:
        return f"{self.vig_method}, sharp book {self.sharp_weight:g}x"


VARIANTS = (
    Variant(PROPORTIONAL, 1.0),
    Variant(POWER, 1.0),
    Variant(PROPORTIONAL, 2.0),
    Variant(POWER, 2.0),
)


@dataclass
class MarketReference:
    """What the walk found. ``rows`` has, by market and version, each closing line's date, the
    market's chance of its first side (home or over) and whether it won; the power method's only on
    the moneylines. ``draws`` has the log losses of two versions on the same lines, by market and
    the pair compared, the second the one in use. ``pushes`` counts the lines that pushed, by
    market, and ``report`` what cleaning left out."""

    games: int = 0
    closes: int = 0
    rows: dict[tuple[str, Variant], list[tuple[date, float, bool]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    draws: dict[tuple[str, Variant, Variant], Draw] = field(default_factory=lambda: defaultdict(Draw))
    pushes: Counter[str] = field(default_factory=Counter)
    report: DropReport = field(default_factory=DropReport)

    def loss(self, market_key: str, variant: Variant) -> tuple[int, float] | None:
        """How many lines a version has of a market, and their log loss."""
        found = self.rows.get((market_key, variant))
        if not found:
            return None
        return len(found), log_loss([one[1] for one in found], [one[2] for one in found])


# The pairs compared: each version against the one the design starts from, proportional with the
# sharp book counted once.
PAIRS = tuple((variant, VARIANTS[0]) for variant in VARIANTS[1:])


def _hold_back(found: Sequence[tuple], first: date, last: date, holdout: bool) -> None:
    for one in found:
        if one[2] == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {HOLDOUT_SEASON}-{(HOLDOUT_SEASON + 1) % 100:02d}, "
                "the season held back. It is scored once, when a stage is finished, and never to tune or "
                "to choose."
            )


def walk_market_reference(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    config: PricerSettings,
    *,
    holdout: bool = False,
) -> MarketReference:
    """Read each game's closing game lines every way of ``VARIANTS`` and set each against what
    happened.

    Raises BacktestError if the dates reach into the season held back without ``holdout``."""
    games = db.execute(queries.FINISHED_GAMES, [first, last]).fetchall()
    _hold_back(games, first, last, holdout)
    found = MarketReference(games=len(games))
    closes = db.execute(queries.CLOSING_GAME_SNAPSHOTS, [first, last]).fetchall()
    found.closes = len(closes)
    data = market_data(db)
    markets = {key: market for key, market in data.markets.items() if key in GAME_LINES}
    by_snapshot: dict[int, tuple[date, float, float]] = {
        int(snapshot_id): (game_date, float(margin), float(total))
        for game_date, _game_id, _season, snapshot_id, _at, margin, total in closes
    }
    taken: dict[int, datetime] = {int(row[3]): row[4] for row in closes}
    ids = sorted(by_snapshot)
    for start in range(0, len(ids), _BATCH):
        some = ids[start : start + _BATCH]
        prices = [one for one in read_odds(db, some) if one.market_key in markets]
        for weight in sorted({variant.sharp_weight for variant in VARIANTS}):
            settings = config.model_copy(update={"sharp_weight": weight})
            read = read_market(prices, markets, data.books, {one: taken[one] for one in some}, settings)
            if weight == VARIANTS[0].sharp_weight:
                found.report.merge(read.report)
            for row in read.rows:
                market = markets[row.market_key]
                if row.is_one_sided or row.outcome != first_side(market):
                    continue
                day, margin, total = by_snapshot[row.snapshot_id]
                side, at = side_of(market, row.outcome, row.line)
                value = {MARGIN: margin, TOTAL: total}[market.stat_name]
                if value == at:
                    if weight == VARIANTS[0].sharp_weight:
                        found.pushes[row.market_key] += 1
                    continue
                won = value > at if side == ABOVE else value < at
                chances = {PROPORTIONAL: row.market_prob, POWER: row.market_prob_power}
                for variant in VARIANTS:
                    chance = chances[variant.vig_method]
                    if variant.sharp_weight == weight and chance is not None:
                        found.rows[row.market_key, variant].append((day, chance, won))
    for market_key in GAME_LINES:
        base = found.rows.get((market_key, VARIANTS[0]), [])
        for variant, against in PAIRS:
            mine = found.rows.get((market_key, variant), [])
            if len(mine) != len(base):
                continue
            draw = found.draws[market_key, variant, against]
            for (day, chance, won), (_, theirs, _) in zip(mine, base, strict=True):
                draw.add_losses(day, log_loss([chance], [won]), log_loss([theirs], [won]))
    return found


def favorites(
    found: MarketReference, weight: float = 1.0
) -> list[tuple[float, int, float, float, float, float, float]]:
    """The moneylines with the sharp book at ``weight``, by band of the favorite's chance in
    proportion: the band's low end, how many, the favorite's average chance in proportion and by the
    power method, how often the favorite won, and the log loss of each method on the band's lines,
    proportional first."""
    proportional = found.rows.get(("h2h", Variant(PROPORTIONAL, weight)), [])
    power = found.rows.get(("h2h", Variant(POWER, weight)), [])
    if len(power) != len(proportional):
        return []
    held: defaultdict[int, list[tuple[float, float, bool, float, float]]] = defaultdict(list)
    for (_, chance, won), (_, other, _) in zip(proportional, power, strict=True):
        flip = chance < 0.5
        favorite, by_power = (1 - chance, 1 - other) if flip else (chance, other)
        band = max(at for at, low in enumerate(FAVORITE_BANDS) if favorite >= low)
        losses = log_loss([chance], [won]), log_loss([other], [won])
        held[band].append((favorite, by_power, won != flip, *losses))
    shown = []
    for band, rows in sorted(held.items()):
        means = [sum(one[at] for one in rows) / len(rows) for at in range(5)]
        shown.append((FAVORITE_BANDS[band], len(rows), means[0], means[1], means[2], means[3], means[4]))
    return shown
