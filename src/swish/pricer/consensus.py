"""Part 2 of the pricer: the books' prices in a snapshot read into one market probability.

The design is in the Pricer tab, under "Reading the market" and "Player props". What was chosen is
in docs/decisions/2026-12-16-the-pricer.md. It reads the odds alone, never a simulation.

A **quote** is one book's market at one line for one player: its two prices, or one where only one
side is posted. Its line is written from the market's first side (home or over), so a home spread of
-4.5 and an away spread of +4.5 are one quote at -4.5.

1. **Clean.** A price is left out when its market isn't priced (the first-quarter and first-basket
   markets), it is a player's and the name matched no player, or its market is settled at a line and
   it has none (``bad_price``). A quote is dropped when a price is 1
   or less, its book's last update is more than ``stale_minutes`` older than the snapshot, its two
   lines don't mirror each other, it is a game line with one side alone, or its margin is below zero
   or above the cap (12 percent for game lines, 15 for props). Every drop is counted by reason in the
   ``DropReport``. A prop with one side alone is kept: books post most milestones and many alternate
   lines that way.
2. **Remove the vig.** Each price's implied probability is 1 over its decimal price. In proportion,
   each is divided by the two's sum. By the power method, both are raised to the one power that makes
   them sum to one, which takes more of the margin from the long shot.
3. **Pick the line.** The line the most books post both sides at, or the most books post at all
   where none posts both, a tie going to the line nearer the median of their lines, and a tie in
   that to the lower line. Each line of an alternate market is a market of its own and is never
   merged.
4. **Combine.** The weighted median across the books that post both sides at that line, a book
   marked sharp counting ``sharp_weight`` times. The market is thin with fewer than ``min_books`` of
   them, however many books post one side alone beside them: their prices still carry the margin, so
   one book posting both sides makes a thin market of its own, and no flag.
5. **One side.** Where no book posts both sides at a line, as for most milestones, the median of the
   books' implied probabilities stands in, with the margin still in it, and the row is marked
   one-sided.

Clean quotes are kept for the comparison's search for the best price (``swish.pricer.compare``):
a book at a line other than the market's stays in it, and so does a book's one side alone.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from swish.common import PricerSettings, PricingRules
from swish.pricer.settle import Market

__all__ = [
    "Book",
    "ConsensusRow",
    "DropReport",
    "Price",
    "Quote",
    "Read",
    "first_side",
    "modal_line",
    "power_devig",
    "proportional_devig",
    "read_market",
    "rules_of",
    "weighted_median",
]

# Why a price was left out, in the order the report shows them.
NOT_PRICED, UNMATCHED, BAD_PRICE, STALE, NOT_MIRRORED, MISSING_SIDE, NEGATIVE_VIG, VIG_ABOVE_CAP = (
    "not_priced", "unmatched_player", "bad_price", "stale", "lines_not_mirrored", "missing_side",
    "negative_vig", "vig_above_cap",
)  # fmt: skip
REASONS = (NOT_PRICED, UNMATCHED, BAD_PRICE, STALE, NOT_MIRRORED, MISSING_SIDE, NEGATIVE_VIG, VIG_ABOVE_CAP)
# Each settle rule's two outcomes, the first being the side a line is written from.
_PAIRS = {
    "moneyline": ("home", "away"),
    "spread": ("home", "away"),
    "total": ("over", "under"),
    "player_over_under": ("over", "under"),
    "player_yes_no": ("yes", "no"),
}


@dataclass(frozen=True)
class Book:
    """One row of market.books, as the pricer reads it."""

    book_key: str
    is_sharp: bool
    is_bettable: bool


@dataclass(frozen=True)
class Price:
    """One row of market.odds."""

    snapshot_id: int
    book_key: str
    market_key: str
    player_id: int | None
    outcome: str
    line: float | None
    price_decimal: float
    book_updated_at: datetime | None = None


@dataclass(frozen=True)
class Quote:
    """One book's market at one line in one snapshot, clean. ``prices`` and ``implied`` are by
    outcome. ``fair`` and ``power`` have the vig removed in proportion and by the power method, and
    ``vig`` is the margin, where both sides are posted."""

    snapshot_id: int
    book_key: str
    market_key: str
    player_id: int | None
    line: float | None
    prices: dict[str, float]
    implied: dict[str, float]
    vig: float | None = None
    fair: dict[str, float] = field(default_factory=dict)
    power: dict[str, float] = field(default_factory=dict)

    @property
    def two_sided(self) -> bool:
        return self.vig is not None

    def line_of(self, outcome: str, market: Market) -> float | None:
        """The line of one outcome: a spread's second side has the other sign."""
        if self.line is None:
            return None
        return -self.line + 0.0 if market.settle_rule == "spread" and outcome == "away" else self.line


@dataclass(frozen=True)
class ConsensusRow:
    """One row of market.consensus."""

    snapshot_id: int
    market_key: str
    player_id: int | None
    outcome: str
    line: float | None
    market_prob: float
    market_prob_power: float | None
    n_books: int
    avg_vig: float | None
    is_thin: bool
    is_one_sided: bool


@dataclass
class DropReport:
    """What cleaning left out: prices by reason and market, and the quotes that stayed."""

    dropped: Counter[tuple[str, str]] = field(default_factory=Counter)
    prices: int = 0
    kept: int = 0

    def add(self, reason: str, market_key: str, prices: int = 1) -> None:
        self.dropped[reason, market_key] += prices

    def by_reason(self) -> dict[str, int]:
        totals: Counter[str] = Counter()
        for (reason, _), count in self.dropped.items():
            totals[reason] += count
        return {reason: totals[reason] for reason in REASONS if totals[reason]}

    def merge(self, other: "DropReport") -> None:
        self.dropped.update(other.dropped)
        self.prices += other.prices
        self.kept += other.kept

    def lines(self) -> list[str]:
        """The report as a person reads it."""
        dropped = sum(self.dropped.values())
        found = [f"{self.prices:,} prices read, {dropped:,} left out, {self.kept:,} quotes kept."]
        for reason, count in self.by_reason().items():
            markets = sorted(
                ((market, number) for (why, market), number in self.dropped.items() if why == reason),
                key=lambda one: (-one[1], one[0]),
            )
            shown = ", ".join(f"{market} {number:,}" for market, number in markets[:4])
            more = f" and {len(markets) - 4} more markets" if len(markets) > 4 else ""
            found.append(f"  {reason.replace('_', ' ')}: {count:,} ({shown}{more})")
        return found


@dataclass(frozen=True)
class Read:
    """One snapshot's market: the consensus rows, every clean quote, and what was left out."""

    rows: list[ConsensusRow]
    quotes: list[Quote]
    report: DropReport


def rules_of(market: Market, config: PricerSettings) -> PricingRules:
    """The thresholds of a market's group."""
    return config.props if market.is_player else config.game_lines


def first_side(market: Market) -> str:
    return _PAIRS[market.settle_rule][0]


def proportional_devig(implied: np.ndarray) -> np.ndarray:
    """Implied probabilities by quote and side, each divided by its quote's sum."""
    implied = np.asarray(implied, dtype=float)
    divided: np.ndarray = implied / implied.sum(axis=-1, keepdims=True)
    return divided


def power_devig(implied: np.ndarray, iterations: int = 80) -> np.ndarray:
    """Implied probabilities by quote and side, each raised to the power that makes its quote's sum
    one, found by halving the interval. A quote that sums to one already is left as it is."""
    implied = np.clip(np.asarray(implied, dtype=float), 1e-12, 1 - 1e-12)
    low = np.full(implied.shape[:-1], 1e-3)
    high = np.full(implied.shape[:-1], 1e3)
    for _ in range(iterations):
        middle = np.sqrt(low * high)
        over = (implied ** middle[..., None]).sum(axis=-1) > 1
        low = np.where(over, middle, low)
        high = np.where(over, high, middle)
    power = np.sqrt(low * high)
    raised: np.ndarray = implied ** power[..., None]
    return raised / raised.sum(axis=-1, keepdims=True)


def weighted_median(values: Sequence[float], weights: Sequence[float]) -> float:
    """The median of values each counted by its weight. With whole weights it is the median of the
    values repeated that many times: where the halfway point falls between two, their average."""
    order = np.argsort(np.asarray(values, dtype=float), kind="stable")
    held = np.asarray(values, dtype=float)[order]
    weight = np.asarray(weights, dtype=float)[order]
    total = float(weight.sum())
    cumulative = np.cumsum(weight)
    half = total / 2
    at = int(np.searchsorted(cumulative, half - 1e-12 * total, side="left"))
    if math.isclose(float(cumulative[at]), half, rel_tol=1e-12) and at + 1 < len(held):
        return float((held[at] + held[at + 1]) / 2)
    return float(held[at])


def modal_line(lines: Sequence[float]) -> float:
    """The line the most books post, one entry for each book. A tie goes to the line nearer the
    median of every book's line, and a tie in that to the lower line."""
    counts = Counter(lines)
    most = max(counts.values())
    middle = float(np.median(lines))
    tied = [line for line, count in counts.items() if count == most]
    return min(tied, key=lambda line: (abs(line - middle), line))


def _key_line(market: Market, outcome: str, line: float | None) -> float | None:
    if market.settle_rule in ("moneyline", "player_yes_no") or line is None:
        return None
    if market.settle_rule == "spread" and outcome == "away":
        return -line + 0.0
    return line


def _groups(
    prices: Iterable[Price], markets: Mapping[str, Market], report: DropReport
) -> dict[tuple[int, str, str, int | None, float | None], dict[str, Price]]:
    """The prices by quote, after the row-level rules."""
    grouped: dict[tuple[int, str, str, int | None, float | None], dict[str, Price]] = defaultdict(dict)
    for price in prices:
        report.prices += 1
        market = markets.get(price.market_key)
        if market is None or not market.is_priced or price.outcome not in _PAIRS.get(market.settle_rule, ()):
            report.add(NOT_PRICED, price.market_key)
            continue
        if market.is_player and price.player_id is None:
            report.add(UNMATCHED, price.market_key)
            continue
        # A market settled at a line needs one: a row without it, or with one that isn't a number, is
        # a broken row.
        if market.settle_rule not in ("moneyline", "player_yes_no") and (
            price.line is None or not math.isfinite(price.line)
        ):
            report.add(BAD_PRICE, price.market_key)
            continue
        key = (
            price.snapshot_id,
            price.book_key,
            price.market_key,
            price.player_id,
            _key_line(market, price.outcome, price.line),
        )
        held = grouped[key].get(price.outcome)
        # Two names matched to one player at one line: the better price is kept, as the parser keeps
        # the better of a price listed twice.
        if held is None or price.price_decimal > held.price_decimal:
            grouped[key][price.outcome] = price
    return grouped


def _not_mirrored(
    grouped: Mapping[tuple[int, str, str, int | None, float | None], dict[str, Price]],
    markets: Mapping[str, Market],
) -> set[tuple[int, str, str, int | None, float | None]]:
    """The quotes of a book's standard market whose two sides were posted at lines that don't
    mirror each other: one side alone at each of two lines, and nothing else."""
    by_market: dict[tuple[int, str, str, int | None], list[tuple[int, str, str, int | None, float | None]]]
    by_market = defaultdict(list)
    for key in grouped:
        by_market[key[:4]].append(key)
    found = set()
    for (_, _, market_key, _), keys in by_market.items():
        market = markets[market_key]
        if market.is_alternate or market.settle_rule in ("moneyline", "player_yes_no") or len(keys) != 2:
            continue
        sides = [set(grouped[key]) for key in keys]
        if all(len(side) == 1 for side in sides) and sides[0] != sides[1]:
            found.update(keys)
    return found


def read_market(
    prices: Iterable[Price],
    markets: Mapping[str, Market],
    books: Mapping[str, Book],
    snapshot_at: Mapping[int, datetime],
    config: PricerSettings,
) -> Read:
    """Read one snapshot's prices, or a group of snapshots', into the market's view."""
    report = DropReport()
    grouped = _groups(prices, markets, report)
    stale_before = {
        snapshot: at - timedelta(minutes=config.stale_minutes) for snapshot, at in snapshot_at.items()
    }
    mirrored_badly = _not_mirrored(grouped, markets)
    survivors: dict[tuple[int, str, str, int | None, float | None], dict[str, Price]] = {}
    for key, sides in grouped.items():
        market_key = key[2]
        if key in mirrored_badly:
            report.add(NOT_MIRRORED, market_key, len(sides))
            continue
        if any(one.price_decimal <= 1.0 or not math.isfinite(one.price_decimal) for one in sides.values()):
            report.add(BAD_PRICE, market_key, len(sides))
            continue
        cutoff = stale_before.get(key[0])
        updated = [one.book_updated_at for one in sides.values() if one.book_updated_at is not None]
        if cutoff is not None and updated and min(updated) < cutoff:
            report.add(STALE, market_key, len(sides))
            continue
        survivors[key] = sides
    quotes: list[Quote] = []
    pairs: list[tuple[int, Quote]] = []
    for key, sides in survivors.items():
        snapshot_id, book_key, market_key, player_id, line = key
        market = markets[market_key]
        # A game line is always posted both ways, so one side alone is a broken row. A prop's one
        # side alone is how books post most milestones and many alternate lines.
        if len(sides) == 1 and not market.is_player:
            report.add(MISSING_SIDE, market_key)
            continue
        prices_of = {outcome: one.price_decimal for outcome, one in sides.items()}
        implied = {outcome: 1 / decimal for outcome, decimal in prices_of.items()}
        if len(sides) == 2:
            vig = sum(implied.values()) - 1
            if vig < 0:
                report.add(NEGATIVE_VIG, market_key, 2)
                continue
            if vig > rules_of(market, config).max_vig:
                report.add(VIG_ABOVE_CAP, market_key, 2)
                continue
        quote = Quote(snapshot_id, book_key, market_key, player_id, line, prices_of, implied)
        if len(sides) == 2:
            pairs.append((len(quotes), quote))
        quotes.append(quote)
    quotes = _devigged(quotes, pairs, markets)
    report.kept = len(quotes)
    return Read(_consensus(quotes, markets, books, config), quotes, report)


def _devigged(
    quotes: list[Quote], pairs: list[tuple[int, Quote]], markets: Mapping[str, Market]
) -> list[Quote]:
    """The two-sided quotes with the vig removed both ways, all at once."""
    if not pairs:
        return quotes
    sides = [_PAIRS[markets[quote.market_key].settle_rule] for _, quote in pairs]
    implied = np.array(
        [
            [quote.implied[first], quote.implied[second]]
            for (_, quote), (first, second) in zip(pairs, sides, strict=True)
        ]
    )
    fair, power = proportional_devig(implied), power_devig(implied)
    found = list(quotes)
    for row, ((at, quote), (first, second)) in enumerate(zip(pairs, sides, strict=True)):
        found[at] = Quote(
            quote.snapshot_id,
            quote.book_key,
            quote.market_key,
            quote.player_id,
            quote.line,
            quote.prices,
            quote.implied,
            float(implied[row].sum() - 1),
            {first: float(fair[row, 0]), second: float(fair[row, 1])},
            {first: float(power[row, 0]), second: float(power[row, 1])},
        )
    return found


def _consensus(
    quotes: Sequence[Quote], markets: Mapping[str, Market], books: Mapping[str, Book], config: PricerSettings
) -> list[ConsensusRow]:
    by_market: dict[tuple[int, str, int | None], list[Quote]] = defaultdict(list)
    for quote in quotes:
        by_market[quote.snapshot_id, quote.market_key, quote.player_id].append(quote)
    rows: list[ConsensusRow] = []
    for (snapshot_id, market_key, player_id), held in sorted(by_market.items(), key=_order):
        market = markets[market_key]
        rules = rules_of(market, config)
        # The line is chosen among the books that post both sides, where any does.
        both_ways = [quote for quote in held if quote.two_sided] or held
        lines_of = [quote.line for quote in both_ways]
        chosen: list[float | None]
        if market.is_alternate:
            chosen = [*sorted({quote.line for quote in held if quote.line is not None})]
        elif all(line is None for line in lines_of):
            chosen = [None]
        else:
            chosen = [modal_line([line for line in lines_of if line is not None])]
        for line in chosen:
            at = [quote for quote in held if quote.line == line]
            # Where any book posts both sides at the line, the market is theirs, with the vig taken
            # off; a book's one side alone still counts in the search for the best price.
            one_sided = not any(quote.two_sided for quote in at)
            if not one_sided:
                at = [quote for quote in at if quote.two_sided]
            outcomes = [
                outcome for outcome in _PAIRS[market.settle_rule] if any(outcome in q.prices for q in at)
            ]
            for outcome in outcomes:
                posting = [quote for quote in at if outcome in quote.prices]
                weights = [
                    config.sharp_weight if books.get(q.book_key, _PLAIN).is_sharp else 1.0 for q in posting
                ]
                if one_sided:
                    prob = weighted_median([q.implied[outcome] for q in posting], weights)
                    power = None
                    vig = None
                else:
                    prob = weighted_median([q.fair[outcome] for q in posting], weights)
                    stored = market.is_player or market.settle_rule == "moneyline"
                    power = weighted_median([q.power[outcome] for q in posting], weights) if stored else None
                    vig = float(np.mean([q.vig for q in posting if q.vig is not None]))
                rows.append(
                    ConsensusRow(
                        snapshot_id,
                        market_key,
                        player_id,
                        outcome,
                        posting[0].line_of(outcome, market),
                        prob,
                        power,
                        len(posting),
                        vig,
                        len(posting) < rules.min_books,
                        one_sided,
                    )
                )
    return rows


_PLAIN = Book("", is_sharp=False, is_bettable=False)


def _order(item: tuple[tuple[int, str, int | None], list[Quote]]) -> tuple[int, str, int]:
    (snapshot_id, market_key, player_id), _ = item
    return snapshot_id, market_key, -1 if player_id is None else player_id
