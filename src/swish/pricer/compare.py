"""Part 3 of the pricer: the model beside the market, the best price on offer, and the flag.

The design is in the Pricer tab, under "Comparing model and market" and "A worked example". What
was chosen is in docs/decisions/2026-12-16-the-pricer.md.

For each side of each market line in a snapshot's consensus:

- **Edge.** The model's chance at the market's line, given no push, less the market probability.
- **Best price.** Every clean price of a bettable book for the side, at whatever line it posts, is
  valued with the model's own shares at that line: the expected profit of one unit is the win share
  times the price's profit, less the loss share. The highest is the best price, so a spread of -5 at
  even money can beat -4.5 at -108. Each line of an alternate market is a market of its own, and is
  shopped only at its line. A book's one-sided price of a prop counts here, though it can't count in
  the market's probability.
- **Off the market.** The best price is marked when its break-even is more than ``off_market_gap``
  below the market probability, moved to the best price's line by the model's own difference
  between the two lines. Such a price is usually stale or a mistake.
- **Flag.** The blend of model and market at the best line (``swish.pricer.blend.blend_at``)
  beats the price's break-even by at least ``flag_edge`` and by more than ``flag_sampling_errors``
  of its sampling error. The blend moves by about its weight times what the model's chance moves,
  so its sampling error is taken as the weight times the model's. A market with no blend weight in
  ``config/pricer.toml``, which is every game line and alternate line today, is never flagged: the
  closing line value test of 2026-12-20 found no edge in the model's own chance there
  (docs/decisions/2026-12-20-closing-line-value.md).
- **Status.** A pricing kept for scoring alone is ``scoring_only``, and a one-sided line
  ``one_sided``, whatever the numbers. Otherwise a side that would be flagged is held back, first
  match winning, as ``thin_market`` (too few books at the line), ``starters_unconfirmed`` (a
  pre-tip run whose starters weren't confirmed by its cutoff), ``market_moved`` (the market has
  moved since the snapshot the run was priced against) or ``large_gap`` (the model's own edge at
  the market's line is above ``large_gap``), and is ``flagged`` when nothing holds it. A side that
  wouldn't be is ``no_edge``.
  So the backtest can report closing line value by status and see whether a hold costs good bets.
- **Blend.** With a weight for the market in ``config/pricer.toml``, the two chances at the
  market's line blended in log odds (``swish.pricer.blend``), and the blend at the best line, which is
  the same number where the best price is at the market's line. Both are stored, with the expected
  profit the second gives. The flag reads the second, so a page can show what a bet was flagged on
  without working it out again.

The model is anything with ``shares`` (``swish.pricer.model.Priced``), so the market can be priced
against itself.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from swish.common import PricerSettings
from swish.pricer.blend import blend, blend_at
from swish.pricer.consensus import Book, ConsensusRow, Quote, rules_of
from swish.pricer.model import Priced
from swish.pricer.settle import Market, Shares

__all__ = [
    "FLAGGED",
    "HELD",
    "LARGE_GAP",
    "MARKET_MOVED",
    "NO_EDGE",
    "ONE_SIDED",
    "SCORING_ONLY",
    "STARTERS_UNCONFIRMED",
    "STATUSES",
    "THIN_MARKET",
    "Edge",
    "Held",
    "compare",
    "market_prob_of",
    "moved",
]

FLAGGED, NO_EDGE, THIN_MARKET, STARTERS_UNCONFIRMED, MARKET_MOVED, LARGE_GAP, ONE_SIDED, SCORING_ONLY = (
    "flagged", "no_edge", "thin_market", "starters_unconfirmed", "market_moved", "large_gap", "one_sided",
    "scoring_only",
)  # fmt: skip
STATUSES = (
    FLAGGED,
    NO_EDGE,
    THIN_MARKET,
    STARTERS_UNCONFIRMED,
    MARKET_MOVED,
    LARGE_GAP,
    ONE_SIDED,
    SCORING_ONLY,
)
# The statuses that hold a flag back, in the order they are tried.
HELD = (THIN_MARKET, STARTERS_UNCONFIRMED, MARKET_MOVED, LARGE_GAP)


@dataclass(frozen=True)
class Held:
    """What holds a pricing's flags back besides its own numbers.

    ``scoring_only`` marks every row: a pricing for scoring alone, such as against a close or a
    snapshot made before the run's pricing time (``swish.pricer.price``). ``props_scoring_only``
    marks the props: a stage 1 run, or a run whose props have no pull at its time.
    ``starters_unconfirmed`` is a pre-tip run's whose starters weren't confirmed by its cutoff.
    ``reference`` is the consensus of the snapshot the run was priced against, for the moved rule.
    """

    scoring_only: bool = False
    props_scoring_only: bool = False
    starters_unconfirmed: bool = False
    reference: Sequence[ConsensusRow] = ()


@dataclass(frozen=True)
class Edge:
    """One row of output.market_edges, without its run and the time it was written."""

    snapshot_id: int
    market_key: str
    player_id: int | None
    outcome: str
    line: float | None
    model_prob: float
    market_prob: float
    edge: float
    blend_prob: float | None
    best_book_key: str | None
    best_line: float | None
    best_price_decimal: float | None
    best_model_prob: float | None
    prob_se: float | None
    ev: float | None
    is_off_market: bool
    status: str
    # The blend at the best line, which the flag is decided on, and the expected profit it gives. None
    # where there is no weight or no best price, and on a row stored before they were kept.
    best_blend_prob: float | None = None
    blend_ev: float | None = None


def market_prob_of(row: ConsensusRow, market: Market, config: PricerSettings) -> float:
    """The market probability an edge is measured against: the power method's where the settings
    choose it and it is stored, else the proportional one, and the books' own on a one-sided row."""
    if row.market_prob_power is not None and rules_of(market, config).vig_method == "power":
        return row.market_prob_power
    return row.market_prob


def _reference_key(row: ConsensusRow, market: Market) -> tuple[str, int | None, str, float | None]:
    """Where a row is found in an earlier snapshot: a standard market by its side, whose line can
    move, and an alternate one by its side and line."""
    return row.market_key, row.player_id, row.outcome, row.line if market.is_alternate else None


def moved(
    row: ConsensusRow, then: ConsensusRow | None, market: Market, config: PricerSettings
) -> bool:  # fmt: skip
    """Whether the market has moved since an earlier snapshot: its probability by more than
    ``moved_prob``, or its line by ``moved_line`` or more."""
    if then is None:
        return False
    rules = rules_of(market, config)
    now_prob, then_prob = market_prob_of(row, market, config), market_prob_of(then, market, config)
    if abs(now_prob - then_prob) > rules.moved_prob + 1e-12:
        return True
    return (
        row.line is not None
        and then.line is not None
        and abs(row.line - then.line) >= rules.moved_line - 1e-12
    )


@dataclass(frozen=True)
class _Best:
    quote: Quote
    line: float | None
    price: float
    shares: Shares
    ev: float


def _best(
    model: Priced, market: Market, row: ConsensusRow, quotes: Iterable[Quote], books: Mapping[str, Book]
) -> _Best | None:
    found: _Best | None = None
    for quote in quotes:
        book = books.get(quote.book_key)
        if book is None or not book.is_bettable or row.outcome not in quote.prices:
            continue
        line = quote.line_of(row.outcome, market)
        # Each alternate line is a market of its own: it is shopped only at its line.
        if market.is_alternate and line != row.line:
            continue
        shares = model.shares(market, row.player_id, row.outcome, line)
        if shares is None or shares.no_push is None:
            continue
        price = quote.prices[row.outcome]
        one = _Best(quote, line, price, shares, shares.ev(price))
        if found is None or (one.ev, -_line_key(one.line), _book_order(one)) > (
            found.ev,
            -_line_key(found.line),
            _book_order(found),
        ):
            found = one
    return found


def _line_key(line: float | None) -> float:
    return 0.0 if line is None else abs(line)


def _book_order(best: _Best) -> tuple[int, ...]:
    """Ties on value go to the earlier book key, by its letters."""
    return tuple(-ord(letter) for letter in best.quote.book_key)


def _blend_ev(best: _Best, best_blend: float) -> float:
    """The expected profit of one unit staked at the best price, by the blend there. The blend is a
    chance given no push, and a push gives the stake back, so the profit is over the games that
    don't push. It is zero where the blend is the price's break-even."""
    return (1 - best.shares.push) * (best_blend * best.price - 1)


def compare(
    model: Priced,
    rows: Sequence[ConsensusRow],
    quotes: Sequence[Quote],
    markets: Mapping[str, Market],
    books: Mapping[str, Book],
    config: PricerSettings,
    held: Held = Held(),
) -> list[Edge]:
    """Every side of every consensus line the model can price, beside the market."""
    by_market: dict[tuple[int, str, int | None], list[Quote]] = {}
    for quote in quotes:
        by_market.setdefault((quote.snapshot_id, quote.market_key, quote.player_id), []).append(quote)
    reference = {
        _reference_key(then, markets[then.market_key]): then
        for then in held.reference
        if then.market_key in markets
    }
    edges: list[Edge] = []
    for row in rows:
        market = markets.get(row.market_key)
        if market is None or not market.is_priced:
            continue
        at_market = model.shares(market, row.player_id, row.outcome, row.line)
        if at_market is None or at_market.no_push is None:
            continue
        rules = rules_of(market, config)
        model_prob = at_market.no_push
        market_prob = market_prob_of(row, market, config)
        edge = model_prob - market_prob
        best = _best(
            model, market, row, by_market.get((row.snapshot_id, row.market_key, row.player_id), []), books
        )
        weight = config.blend.get(row.market_key)
        candidate, off_market = False, False
        best_prob = se = best_blend = None
        if best is not None:
            best_prob, se = best.shares.no_push, best.shares.sampling_error
            assert best_prob is not None
            moved_market = market_prob + (best_prob - model_prob)
            off_market = moved_market - 1 / best.price > rules.off_market_gap
            if weight is not None:
                best_blend = blend_at(best_prob, model_prob, market_prob, weight)
                gap = best_blend - 1 / best.price
                candidate = gap >= rules.flag_edge - 1e-12 and (
                    se is None or gap > rules.flag_sampling_errors * weight * se
                )
        edges.append(
            Edge(
                snapshot_id=row.snapshot_id,
                market_key=row.market_key,
                player_id=row.player_id,
                outcome=row.outcome,
                line=row.line,
                model_prob=model_prob,
                market_prob=market_prob,
                edge=edge,
                blend_prob=None if weight is None else blend(model_prob, market_prob, weight),
                best_book_key=None if best is None else best.quote.book_key,
                best_line=None if best is None else best.line,
                best_price_decimal=None if best is None else best.price,
                best_model_prob=best_prob,
                prob_se=se,
                ev=None if best is None else best.ev,
                is_off_market=off_market,
                status=_status(row, market, candidate, edge, held, reference, config),
                best_blend_prob=best_blend,
                blend_ev=None if best is None or best_blend is None else _blend_ev(best, best_blend),
            )
        )
    return edges


def _status(
    row: ConsensusRow,
    market: Market,
    candidate: bool,
    edge: float,
    held: Held,
    reference: Mapping[tuple[str, int | None, str, float | None], ConsensusRow],
    config: PricerSettings,
) -> str:
    if held.scoring_only or (held.props_scoring_only and market.is_player):
        return SCORING_ONLY
    if row.is_one_sided:
        return ONE_SIDED
    if not candidate:
        return NO_EDGE
    if row.is_thin:
        return THIN_MARKET
    if held.starters_unconfirmed:
        return STARTERS_UNCONFIRMED
    if moved(row, reference.get(_reference_key(row, market)), market, config):
        return MARKET_MOVED
    if edge > rules_of(market, config).large_gap:
        return LARGE_GAP
    return FLAGGED
