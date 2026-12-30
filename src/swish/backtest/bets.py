"""Bets scored: every priced side set against the closing line and against what happened.

The design is in the Backtest and scoring tab, under "Scoring against the market": "for each flagged
bet, the closing market probability of that side minus the break-even probability of the price
taken", and "flat one-unit stakes on flagged bets, reported for reference only". What was chosen is
in docs/decisions/2026-12-20-closing-line-value.md.

A **bet** is one side of one market line as the pricer set it beside the market
(``swish.pricer.compare.Edge``), taken at the best price on offer at whatever line that book
posted. Every priced side with a price is a bet here, flagged or not, so that the flagged ones can
be set beside the ones each hold kept back and beside the sides with no edge.

- **Closing line value** is the closing market's chance of the side at the line the bet was taken
  at, given no push, less the price's break-even, one over the decimal price. Above zero, the bet
  was made at a better price than the market closed at.
- **The closing chance at the bet's line** (``closing_price``). Where the close posts that line, in
  the market itself or among its alternate lines, the chance is the close's own. Where the line has
  moved, it is the close's chance at its own line moved to the bet's by how results have fallen
  around closing lines (``Around``): the design's "history of final margins against closing
  spreads, and of final scores against closing totals", and for a prop "the history of results
  against closing lines for that statistic". A close with one side alone still has the books'
  margin in it and measures nothing. A thin close, fewer than ``min_books`` posting both sides, is
  one or two books' chance and is kept apart, as the stage 2 gate keeps it.
- **Profit** is of one unit staked at the price taken: the price less one for a win, minus one for
  a loss and nothing for a push. A player who didn't play is a void bet, left out of everything
  and counted.
- **Ranges** come from resampling whole game dates (``summarize``), since one night's bets rise and
  fall together.

Nothing here reads a database or a clock. ``swish.backtest.edges`` makes the bets of past seasons
and ``swish.backtest.live`` those of the live runs.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache

import numpy as np

from swish.backtest.scoring import RANGE, RESAMPLES, SEED
from swish.common import PricerSettings
from swish.common.runs import RUNS
from swish.pricer.blend import blend_at
from swish.pricer.compare import (
    FLAGGED,
    HELD,
    LARGE_GAP,
    MARKET_MOVED,
    SCORING_ONLY,
    STATUSES,
    Edge,
    market_prob_of,
)
from swish.pricer.consensus import ConsensusRow
from swish.pricer.model import MARGIN, TOTAL, side_of
from swish.pricer.settle import ABOVE, Market
from swish.pricer.stats import COMBINATIONS

__all__ = [
    "ALTERNATE",
    "ALTERNATES",
    "GAME_LINES",
    "GROUPS",
    "HISTORY",
    "HOWS",
    "LEAST_BEYOND",
    "LEAST_HISTORY",
    "LOSS",
    "NO_CLOSE",
    "NO_HISTORY",
    "ONE_SIDED_CLOSE",
    "OUTCOMES",
    "PROPS",
    "PUSH",
    "RESAMPLES",
    "RESULTS",
    "RULES",
    "SAME_LINE",
    "SEED",
    "UNSETTLED",
    "VOID",
    "WIN",
    "Around",
    "Bet",
    "ClosePrice",
    "Results",
    "Score",
    "Summary",
    "Table",
    "bet_of",
    "closes_of",
    "closing_price",
    "group_of",
    "joined",
    "kin_of",
    "moved_chance",
    "player_line",
    "resampled",
    "scored",
    "scores_of",
    "segment_scores",
    "segments",
    "settle",
    "summarize",
    "table_from_rows",
    "table_of",
]

# How a bet ended. A void bet is a prop of a player who didn't play, and an unsettled one has no
# result yet, or a statistic the box score doesn't have.
WIN, LOSS, PUSH, VOID, UNSETTLED = "win", "loss", "push", "void", "unsettled"
RESULTS = (WIN, LOSS, PUSH, VOID, UNSETTLED)
# Where a bet's closing chance came from: the close at the bet's own line, a closing alternate line,
# or the close moved to the bet's line by the history of results. And why it has none: the game or
# the market has no close, the close has one side alone, or too few results stand around such a line.
SAME_LINE, ALTERNATE, HISTORY = "line", "alternate", "history"
NO_CLOSE, ONE_SIDED_CLOSE, NO_HISTORY = "no_close", "one_sided_close", "no_history"
HOWS = (SAME_LINE, ALTERNATE, HISTORY, NO_CLOSE, ONE_SIDED_CLOSE, NO_HISTORY)
OUTCOMES = ("home", "away", "over", "under", "yes", "no")
# The three groups the markets are reported in. The design tests the props as one group, "since
# testing 17 statistics one by one would let some pass by luck".
GAME_LINES, PROPS, ALTERNATES = "game_lines", "props", "alternates"
GROUPS = (GAME_LINES, PROPS, ALTERNATES)
# The fewest past results around a closing line that a moved line's chance is read from.
LEAST_HISTORY = 200
# The fewest of them that must have fallen further from their closing line than the bet's line is
# from this one, on its side. Past the last few, the history says only that results there are rare.
LEAST_BEYOND = 5
# A player's statistics by their names in market.markets, in the order ``player_line`` takes them.
_BOX_STATS = (
    "points", "rebounds", "assists", "threes_made", "steals", "blocks", "turnovers", "field_goals_made",
    "free_throws_made", "free_throws_attempted",
)  # fmt: skip
_MILESTONE_STATS = ("points", "rebounds", "assists", "steals", "blocks")
_NO_LINE = ("moneyline", "player_yes_no")


def group_of(market: Market) -> str:
    """The group a market is reported in."""
    if not market.is_player:
        return GAME_LINES
    return ALTERNATES if market.is_alternate else PROPS


@dataclass(frozen=True)
class Bet:
    """One side of one market line, taken at the best price on offer.

    ``line`` is the market's line when it was priced and ``best_line`` the line of the price taken,
    each from the side's own team for a spread. ``model_prob`` and ``market_prob`` are at the
    market's line, and ``best_model_prob`` and ``blend_prob`` at the line taken, all given no push.
    ``is_thin`` and ``is_one_sided`` are the market's when it was priced, ``starters_unconfirmed`` a
    pre-tip run's whose starters weren't confirmed, and ``stale`` a live run's whose inputs were out
    of date. ``close_prob`` is the closing market's chance of the side at the line taken,
    ``close_how`` where it came from or why there is none, and ``close_thin`` whether that close
    was a thin market's.
    """

    game_date: date
    game_id: str
    cutoff: str
    market_key: str
    player_id: int | None
    outcome: str
    line: float | None
    status: str
    model_prob: float
    market_prob: float
    blend_prob: float | None
    book_key: str
    best_line: float | None
    price: float
    best_model_prob: float
    is_off_market: bool = False
    is_thin: bool = False
    is_one_sided: bool = False
    starters_unconfirmed: bool = False
    stale: bool = False
    close_prob: float | None = None
    close_how: str = NO_CLOSE
    close_thin: bool = False
    result: str = UNSETTLED

    @property
    def break_even(self) -> float:
        """The chance at which the price taken breaks even."""
        return 1 / self.price

    @property
    def clv(self) -> float | None:
        """The closing line value: the close's chance of the side less the price's break-even."""
        return None if self.close_prob is None else self.close_prob - self.break_even

    @property
    def profit(self) -> float | None:
        """What one unit staked made, or None for a bet that is void or not settled."""
        if self.result == WIN:
            return self.price - 1
        if self.result == LOSS:
            return -1.0
        return 0.0 if self.result == PUSH else None


def bet_of(
    game_date: date,
    game_id: str,
    cutoff: str,
    edge: Edge,
    config: PricerSettings,
    *,
    is_thin: bool = False,
    is_one_sided: bool = False,
    starters_unconfirmed: bool = False,
    stale: bool = False,
) -> Bet | None:
    """The bet one priced side is, or None where it isn't one: a pricing for scoring alone, which
    nothing could have acted on, and a side no bettable book priced.

    The blend is stored at the market's line, and the price taken can be at another. The blend at
    the line taken is the one the pricer's flag reads (``swish.pricer.blend.blend_at``): of the
    model's chance there and the market's moved there by the model's own difference between the two
    lines."""
    if (
        edge.status == SCORING_ONLY
        or edge.best_book_key is None
        or edge.best_price_decimal is None
        or edge.best_model_prob is None
    ):
        return None
    weight = config.blend.get(edge.market_key)
    blended = None
    if weight is not None:
        blended = blend_at(edge.best_model_prob, edge.model_prob, edge.market_prob, weight)
    return Bet(
        game_date=game_date,
        game_id=game_id,
        cutoff=cutoff,
        market_key=edge.market_key,
        player_id=edge.player_id,
        outcome=edge.outcome,
        line=edge.line,
        status=edge.status,
        model_prob=edge.model_prob,
        market_prob=edge.market_prob,
        blend_prob=blended,
        book_key=edge.best_book_key,
        best_line=edge.best_line,
        price=edge.best_price_decimal,
        best_model_prob=edge.best_model_prob,
        is_off_market=edge.is_off_market,
        is_thin=is_thin,
        is_one_sided=is_one_sided,
        starters_unconfirmed=starters_unconfirmed,
        stale=stale,
    )


# The closing line.


@dataclass(frozen=True)
class ClosePrice:
    """The closing market's chance of one side at one line, given no push: where it came from, or
    with no chance, why there is none; and whether the close it was read from was a thin market."""

    chance: float | None
    how: str
    is_thin: bool = False


def kin_of(markets: Mapping[str, Market]) -> dict[str, tuple[str, ...]]:
    """For each market, the markets settled the same way on the same number: itself and the
    alternate lines of its statistic. The standard market is first."""
    families: defaultdict[tuple[str, str, str, str], list[Market]] = defaultdict(list)
    for market in markets.values():
        if market.is_priced:
            families[market.scope, market.period, market.stat_name, market.settle_rule].append(market)
    found: dict[str, tuple[str, ...]] = {}
    for family in families.values():
        keys = tuple(
            one.market_key for one in sorted(family, key=lambda one: (one.is_alternate, one.market_key))
        )
        for key in keys:
            found[key] = keys
    return found


def closes_of(
    rows: Iterable[tuple[str, ConsensusRow]],
) -> dict[str, dict[tuple[str, int | None], list[ConsensusRow]]]:
    """Each game's close, from its closing snapshots' consensus rows: by game, then by market and
    player, every side and line the close has."""
    found: dict[str, dict[tuple[str, int | None], list[ConsensusRow]]] = {}
    for game_id, row in rows:
        found.setdefault(game_id, {}).setdefault((row.market_key, row.player_id), []).append(row)
    return found


class Around:
    """How results have fallen around closing lines, by market: for each past close of a standard
    market, the line on the number the market settles on and what the number came to.

    ``spread`` gives, for a closing line, how far above and below it the results of such lines
    fell. Lines on a whole number are kept apart from lines on a half, as only the first can push.
    A game line reads every past close of its market. A prop reads the closes nearest its line, as
    many lines out as it takes to have ``least`` of them, since a count at a line of 25.5 spreads
    wider than one at 8.5.
    """

    def __init__(self, rows: Iterable[tuple[str, float, float]], least: int = LEAST_HISTORY) -> None:
        held: defaultdict[tuple[str, bool], list[tuple[float, float]]] = defaultdict(list)
        for market_key, at, value in rows:
            held[market_key, float(at).is_integer()].append((float(at), float(value) - float(at)))
        self.least = least
        self._lines: dict[tuple[str, bool], np.ndarray] = {}
        self._apart: dict[tuple[str, bool], np.ndarray] = {}
        for key, pairs in held.items():
            ordered = np.array(sorted(pairs), dtype=float).reshape(-1, 2)
            self._lines[key], self._apart[key] = ordered[:, 0], ordered[:, 1]
        self._found: dict[tuple[str, float, bool], tuple[np.ndarray, np.ndarray, float] | None] = {}

    def count(self, market_key: str) -> int:
        """How many past closes of a market are held."""
        return sum(len(lines) for (key, _), lines in self._lines.items() if key == market_key)

    def spread(
        self, market_key: str, at: float, nearest: bool
    ) -> tuple[np.ndarray, np.ndarray, float] | None:
        """How results fell around closing lines like ``at``: the distances above it and those
        below it, each sorted, and the share that landed on it. None with fewer than ``least``, or
        with none above or none below."""
        key = (market_key, float(at), nearest)
        if key not in self._found:
            self._found[key] = self._spread(market_key, float(at), nearest)
        return self._found[key]

    def _spread(
        self, market_key: str, at: float, nearest: bool
    ) -> tuple[np.ndarray, np.ndarray, float] | None:
        kind = (market_key, at.is_integer())
        if kind not in self._lines or len(self._lines[kind]) < self.least:
            return None
        apart = self._apart[kind]
        if nearest:
            away = np.abs(self._lines[kind] - at)
            # The distance of the ``least``-th nearest line, and every close out to it.
            reach = np.partition(away, self.least - 1)[self.least - 1]
            apart = apart[away <= reach + 1e-9]
        above, below = np.sort(apart[apart > 0]), np.sort(apart[apart < 0])
        if not len(above) or not len(below):
            return None
        return above, below, float(np.mean(apart == 0))


def _share(sorted_values: np.ndarray, low: float, high: float) -> float:
    """The share of sorted values from ``low`` to ``high``, both ends counted."""
    first = np.searchsorted(sorted_values, low - 1e-9, side="left")
    last = np.searchsorted(sorted_values, high + 1e-9, side="right")
    return float(last - first) / len(sorted_values)


def _beyond(sorted_values: np.ndarray, delta: float) -> int:
    """How many sorted distances from a line are further from it than ``delta``, on ``delta``'s
    side."""
    if delta > 0:
        return int(len(sorted_values) - np.searchsorted(sorted_values, delta + 1e-9, side="right"))
    return int(np.searchsorted(sorted_values, delta - 1e-9, side="left"))


def moved_chance(
    side: str,
    at_close: float,
    chance: float,
    at_bet: float,
    spread: tuple[np.ndarray, np.ndarray, float],
    least_beyond: int = LEAST_BEYOND,
) -> float | None:
    """The closing market's chance of a side at a line it didn't close at.

    ``chance`` is the close's chance of the side at its own line, ``at_close``, given no push, and
    ``spread`` how results have fallen around such lines (``Around.spread``). The close says how
    likely the number is to land above its line and below it. Past results say only where it lands
    within each: the chance of the number between the two lines is the close's chance of that side
    of its line times the share of past results on that side that fell no further than the bet's
    line. So at the closing line itself the chance is the close's own, whatever the history.

    None where the bet's line would push every time, and where fewer than ``least_beyond`` past
    results fell further from their closing line than the bet's line is from this one. Out there the
    count would give a chance of nothing, or of a few in a hundred that rests on one or two games,
    and the bet is left without a closing chance instead."""
    above, below, on = spread
    up = chance if side == ABOVE else 1 - chance
    delta = at_bet - at_close
    if delta != 0 and _beyond(above if delta > 0 else below, delta) < least_beyond:
        return None
    if delta > 0:
        over = (1 - on) * up * (1 - _share(above, 0.0, delta))
        level = (1 - on) * up * _share(above, delta, delta)
    elif delta < 0:
        over = (1 - on) * up + on + (1 - on) * (1 - up) * (1 - _share(below, -np.inf, delta))
        level = (1 - on) * (1 - up) * _share(below, delta, delta)
    else:
        over, level = (1 - on) * up, on
    decided = 1 - level
    if decided <= 0:
        return None
    win = over if side == ABOVE else 1 - over - level
    return min(max(win / decided, 0.0), 1.0)


def closing_price(
    market: Market,
    player_id: int | None,
    outcome: str,
    line: float | None,
    close: Mapping[tuple[str, int | None], Sequence[ConsensusRow]],
    markets: Mapping[str, Market],
    kin: Mapping[str, tuple[str, ...]],
    around: Around,
    config: PricerSettings,
) -> ClosePrice:
    """The closing market's chance of one side at ``line``, the line a bet was taken at.

    ``close`` is the game's close, as ``closes_of`` gives it. The chance is read, in this order,
    from a close at that line, of the standard market, of the bet's own market or of another
    alternate line; and from the standard market's close moved to it by the history of results.
    Of the closes at the line, one that isn't thin is taken before one that is: an alternate line
    one book posted both sides of is no measure where the standard market closed at the same line
    with eight."""

    def sides(key: str) -> list[ConsensusRow]:
        return [row for row in close.get((key, player_id), ()) if row.outcome == outcome]

    if market.settle_rule in _NO_LINE:
        found = sides(market.market_key)
        if not found:
            return ClosePrice(None, NO_CLOSE)
        if found[0].is_one_sided:
            return ClosePrice(None, ONE_SIDED_CLOSE)
        return ClosePrice(market_prob_of(found[0], market, config), SAME_LINE, found[0].is_thin)
    if line is None:
        return ClosePrice(None, NO_CLOSE)
    family = kin.get(market.market_key, (market.market_key,))
    standard = family[0]
    one_sided = False
    at_line: list[tuple[str, ConsensusRow]] = []
    # The standard market first, then the bet's own and the other alternate lines.
    for key in dict.fromkeys((standard, market.market_key, *family)):
        for row in sides(key):
            if row.line is None or abs(row.line - line) > 1e-9:
                continue
            if row.is_one_sided:
                one_sided = True
            else:
                at_line.append((key, row))
    if at_line:
        key, row = next((one for one in at_line if not one[1].is_thin), at_line[0])
        own = key == market.market_key or not markets[key].is_alternate
        return ClosePrice(
            market_prob_of(row, markets[key], config), SAME_LINE if own else ALTERNATE, row.is_thin
        )
    posted = [row for row in sides(standard) if row.line is not None]
    anchors = [row for row in posted if not row.is_one_sided]
    if not anchors:
        return ClosePrice(None, ONE_SIDED_CLOSE if one_sided or posted else NO_CLOSE)
    anchor = anchors[0]
    side, at_bet = side_of(market, outcome, line)
    _, at_close = side_of(markets[standard], outcome, anchor.line)
    spread = around.spread(standard, at_close, nearest=market.is_player)
    if spread is None:
        return ClosePrice(None, NO_HISTORY)
    chance = moved_chance(side, at_close, market_prob_of(anchor, markets[standard], config), at_bet, spread)
    if chance is None:
        return ClosePrice(None, NO_HISTORY)
    return ClosePrice(chance, HISTORY, anchor.is_thin)


# What happened.


def player_line(counts: Sequence[float | None]) -> dict[str, float]:
    """What a player did, by the names of market.markets: his points, rebounds, assists, threes,
    steals, blocks, turnovers, field goals, and free throws made and attempted, in that order, the
    sums the books post props on, and 1 or 0 for a double-double and a triple-double. A count the
    box score doesn't have is left out, with every sum made of it."""
    line = {name: float(count) for name, count in zip(_BOX_STATS, counts, strict=True) if count is not None}
    for name, parts in COMBINATIONS.items():
        if all(part in line for part in parts):
            line[name] = float(sum(line[part] for part in parts))
    if all(name in line for name in _MILESTONE_STATS):
        reached = sum(line[name] >= 10 for name in _MILESTONE_STATS)
        line["double_double"], line["triple_double"] = float(reached >= 2), float(reached >= 3)
    return line


@dataclass(frozen=True)
class Results:
    """What happened in one finished game: the home team's margin, both teams' points, and each
    player who played, as ``player_line`` gives him."""

    margin: float
    total: float
    players: Mapping[int, Mapping[str, float]]

    def value(self, market: Market, player_id: int | None) -> tuple[float | None, bool]:
        """The number a market settles on, and whether the bet is void: a prop of a player who
        didn't play. None for a number the box score doesn't have."""
        if not market.is_player:
            return {MARGIN: self.margin, TOTAL: self.total}.get(market.stat_name), False
        if player_id is None or player_id not in self.players:
            return None, True
        return self.players[player_id].get(market.stat_name), False


def settle(market: Market, outcome: str, line: float | None, value: float) -> str:
    """Whether one side of one line won, lost or pushed, on the number its market settles on."""
    side, at = side_of(market, outcome, line)
    if value == at:
        return PUSH
    return WIN if (value > at) == (side == ABOVE) else LOSS


def scored(
    bet: Bet,
    close: Mapping[tuple[str, int | None], Sequence[ConsensusRow]],
    results: Results | None,
    markets: Mapping[str, Market],
    kin: Mapping[str, tuple[str, ...]],
    around: Around,
    config: PricerSettings,
) -> Bet:
    """A bet with its closing chance and its result. ``results`` is None for a game with none yet."""
    market = markets[bet.market_key]
    price = closing_price(
        market, bet.player_id, bet.outcome, bet.best_line, close, markets, kin, around, config
    )
    result = UNSETTLED
    if results is not None:
        value, void = results.value(market, bet.player_id)
        if void:
            result = VOID
        elif value is not None:
            result = settle(market, bet.outcome, bet.best_line, value)
    return replace(bet, close_prob=price.chance, close_how=price.how, close_thin=price.is_thin, result=result)


# Many bets, in columns.

_FLOATS = (
    "line", "model_prob", "market_prob", "blend_prob", "best_line", "price", "best_model_prob", "close_prob",
)  # fmt: skip
_FLAGS = ("is_off_market", "is_thin", "is_one_sided", "starters_unconfirmed", "stale", "close_thin")
_WORDS = {"cutoff": RUNS, "outcome": OUTCOMES, "status": STATUSES, "close_how": HOWS, "result": RESULTS}


@dataclass
class Table:
    """Many bets, a column for each field: a season of priced sides is over a million rows.

    A word from a fixed list (the cutoff, the side, the status, where the close came from and the
    result) is kept as its place in the list, and a market and a book as its place in
    ``market_keys`` and ``book_keys``. A number a bet lacks is NaN and a player it lacks is -1.
    """

    market_keys: tuple[str, ...]
    book_keys: tuple[str, ...]
    groups: tuple[str, ...]
    columns: dict[str, np.ndarray]

    def __len__(self) -> int:
        return len(self.columns["price"])

    def where(self, mask: np.ndarray) -> "Table":
        """The rows a mask keeps."""
        return replace(self, columns={name: column[mask] for name, column in self.columns.items()})

    def word(self, column: str, word: str) -> np.ndarray:
        """The rows whose ``column`` is ``word``: a cutoff, an outcome, a status, a close or a result."""
        mask: np.ndarray = self.columns[column] == _WORDS[column].index(word)
        return mask

    def market(self, market_key: str) -> np.ndarray:
        if market_key not in self.market_keys:
            return np.zeros(len(self), dtype=bool)
        mask: np.ndarray = self.columns["market"] == self.market_keys.index(market_key)
        return mask

    def group(self, group: str) -> np.ndarray:
        """The rows of one of ``GROUPS``."""
        mine = np.array([one == group for one in self.groups], dtype=bool)
        mask: np.ndarray = mine[self.columns["market"]] if len(mine) else np.zeros(len(self), dtype=bool)
        return mask

    @property
    def break_even(self) -> np.ndarray:
        found: np.ndarray = 1 / self.columns["price"]
        return found

    @property
    def void(self) -> np.ndarray:
        return self.word("result", VOID)

    @property
    def clv(self) -> np.ndarray:
        """Each bet's closing line value. NaN where it has none: no close at its line, a thin
        close, or a void bet."""
        measured = ~self.columns["close_thin"] & ~self.void
        found: np.ndarray = np.where(measured, self.columns["close_prob"] - self.break_even, np.nan)
        return found

    @property
    def profit(self) -> np.ndarray:
        """What one unit staked on each bet made. NaN for a bet that is void or not settled."""
        profit = np.full(len(self), np.nan)
        profit[self.word("result", WIN)] = self.columns["price"][self.word("result", WIN)] - 1
        profit[self.word("result", LOSS)] = -1.0
        profit[self.word("result", PUSH)] = 0.0
        return profit

    @property
    def model_gap(self) -> np.ndarray:
        """The model's chance at the line taken less the price's break-even."""
        found: np.ndarray = self.columns["best_model_prob"] - self.break_even
        return found

    @property
    def blend_gap(self) -> np.ndarray:
        """The blend's chance at the line taken less the price's break-even. NaN without a blend."""
        found: np.ndarray = self.columns["blend_prob"] - self.break_even
        return found

    def rows(self) -> dict[str, np.ndarray]:
        """The columns as they are written to a file: every word spelled out, with each bet's
        closing line value and profit."""
        found: dict[str, np.ndarray] = {
            "game_date": self.columns["game_date"],
            "game_id": self.columns["game_id"],
            "market_key": np.array(self.market_keys, dtype=object)[self.columns["market"]],
            "player_id": self.columns["player_id"],
            "book_key": np.array(self.book_keys, dtype=object)[self.columns["book"]],
        }
        for name, words in _WORDS.items():
            found[name] = np.array(words, dtype=object)[self.columns[name]]
        for name in (*_FLOATS, *_FLAGS):
            found[name] = self.columns[name]
        found["clv"], found["profit"] = self.clv, self.profit
        return found


def _nan(value: float | None) -> float:
    return np.nan if value is None else value


def table_of(bets: Sequence[Bet], markets: Mapping[str, Market], book_keys: Iterable[str]) -> Table:
    """Bets as a table. ``markets`` and ``book_keys`` are the seed tables', so that every table of
    one database numbers its markets and books the same way and tables can be joined."""
    market_keys, books = tuple(sorted(markets)), tuple(sorted(book_keys))
    market_at = {key: at for at, key in enumerate(market_keys)}
    book_at = {key: at for at, key in enumerate(books)}
    columns: dict[str, np.ndarray] = {
        "game_date": np.array([bet.game_date for bet in bets], dtype="datetime64[D]"),
        "game_id": np.array([bet.game_id for bet in bets], dtype="U16"),
        "market": np.array([market_at[bet.market_key] for bet in bets], dtype=np.int16),
        "player_id": np.array(
            [-1 if bet.player_id is None else bet.player_id for bet in bets], dtype=np.int64
        ),
        "book": np.array([book_at[bet.book_key] for bet in bets], dtype=np.int16),
    }
    for name, words in _WORDS.items():
        at = {word: place for place, word in enumerate(words)}
        columns[name] = np.array([at[getattr(bet, name)] for bet in bets], dtype=np.int8)
    for name in _FLOATS:
        columns[name] = np.array([_nan(getattr(bet, name)) for bet in bets], dtype=float)
    for name in _FLAGS:
        columns[name] = np.array([getattr(bet, name) for bet in bets], dtype=bool)
    return Table(market_keys, books, tuple(group_of(markets[key]) for key in market_keys), columns)


def table_from_rows(
    rows: Mapping[str, np.ndarray], markets: Mapping[str, Market], book_keys: Iterable[str]
) -> Table:
    """A table from the columns ``Table.rows`` gives, as they are read back from a file."""
    market_keys, books = tuple(sorted(markets)), tuple(sorted(book_keys))

    def places(words: Sequence[str], column: np.ndarray, kind: type) -> np.ndarray:
        at = {word: place for place, word in enumerate(words)}
        return np.array([at[word] for word in column], dtype=kind)

    columns: dict[str, np.ndarray] = {
        "game_date": np.asarray(rows["game_date"]).astype("datetime64[D]"),
        "game_id": np.asarray(rows["game_id"]).astype("U16"),
        "market": places(market_keys, rows["market_key"], np.int16),
        "player_id": np.asarray(rows["player_id"]).astype(np.int64),
        "book": places(books, rows["book_key"], np.int16),
    }
    for name, words in _WORDS.items():
        columns[name] = places(words, rows[name], np.int8)
    for name in _FLOATS:
        columns[name] = np.asarray(rows[name], dtype=float)
    for name in _FLAGS:
        columns[name] = np.asarray(rows[name], dtype=bool)
    return Table(market_keys, books, tuple(group_of(markets[key]) for key in market_keys), columns)


def joined(tables: Sequence[Table]) -> Table:
    """Tables of one database's bets, laid end to end."""
    first = tables[0]
    return replace(
        first,
        columns={name: np.concatenate([table.columns[name] for table in tables]) for name in first.columns},
    )


# Scores.


@dataclass(frozen=True)
class Summary:
    """Some bets, scored.

    ``bets`` counts them without the void ones, which ``void`` counts, on ``dates`` game dates.
    ``clv`` is the mean closing line value over the ``closes`` bets that have one, on
    ``clv_dates`` dates. ``clv_low`` and ``clv_high`` bound the middle 90 percent of it over
    resamples of those dates, and ``clv_above`` is the share of resamples in which it was above
    zero; the three are None on fewer than two dates, where every resample is the same. ``roi`` is
    the mean profit of one unit over the ``settled`` bets, on ``roi_dates`` dates, with the same
    three. ``won`` is the share of the ``decided`` bets, those that didn't push, that won. ``edge``
    is the mean of the model's chance at the line taken less the price's break-even.
    """

    bets: int
    void: int
    dates: int
    closes: int
    clv_dates: int
    clv: float | None
    clv_low: float | None
    clv_high: float | None
    clv_above: float | None
    settled: int
    roi_dates: int
    roi: float | None
    roi_low: float | None
    roi_high: float | None
    roi_above: float | None
    decided: int
    won: float | None
    edge: float | None


@lru_cache(maxsize=8)
def _drawn(dates: int, resamples: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, dates, size=(resamples, dates))


def resampled(
    values: np.ndarray, dates: np.ndarray, resamples: int, seed: int
) -> tuple[int, int, float | None, float | None, float | None, float | None]:
    """How many of the values aren't NaN and on how many dates, their mean, the middle of it over
    resamples of those dates and the share of resamples in which it was above zero.

    Only the dates that have a value are resampled. A date whose bets have none, as with a prop
    whose close was thin or a game not settled yet, would otherwise be drawn as an empty date, and
    each resample would hold a different number of dates with anything on them.

    On one date every resample is that date, so the range would be a point and the share above
    zero all or nothing. With fewer than two dates the three are None."""
    held = ~np.isnan(values)
    count = int(held.sum())
    if not count:
        return 0, 0, None, None, None, None
    days, day = np.unique(dates[held], return_inverse=True)
    mean = float(values[held].sum() / count)
    if len(days) < 2:
        return count, len(days), mean, None, None, None
    sums = np.bincount(day, weights=values[held], minlength=len(days))
    counts = np.bincount(day, minlength=len(days)).astype(float)
    drawn = _drawn(len(days), resamples, seed)
    means = sums[drawn].sum(axis=1) / counts[drawn].sum(axis=1)
    low, high = np.quantile(means, [(1 - RANGE) / 2, (1 + RANGE) / 2])
    return count, len(days), mean, float(low), float(high), float(np.mean(means > 0))


def summarize(
    table: Table, mask: np.ndarray | None = None, *, resamples: int = RESAMPLES, seed: int = SEED
) -> Summary:
    """Score some of a table's bets, or all of them: closing line value and the profit of flat
    one-unit stakes, each with its range from resampling whole game dates."""
    rows = table if mask is None else table.where(mask)
    void = rows.void
    kept = rows.where(~void)
    dates = kept.columns["game_date"]
    closes, clv_dates, clv, clv_low, clv_high, clv_above = resampled(kept.clv, dates, resamples, seed)
    profit = kept.profit
    settled, roi_dates, roi, roi_low, roi_high, roi_above = resampled(profit, dates, resamples, seed)
    decided = int(np.sum(profit > 0) + np.sum(profit < 0))
    return Summary(
        bets=len(kept),
        void=int(void.sum()),
        dates=len(np.unique(dates)),
        closes=closes,
        clv_dates=clv_dates,
        clv=clv,
        clv_low=clv_low,
        clv_high=clv_high,
        clv_above=clv_above,
        settled=settled,
        roi_dates=roi_dates,
        roi=roi,
        roi_low=roi_low,
        roi_high=roi_high,
        roi_above=roi_above,
        decided=decided,
        won=float(np.sum(profit > 0)) / decided if decided else None,
        edge=float(np.mean(kept.model_gap)) if len(kept) else None,
    )


# The ways of choosing bets that are set side by side. Each takes a table and gives the rows it
# would bet.


def _flagged(table: Table) -> np.ndarray:
    return table.word("status", FLAGGED)


def _candidates(table: Table) -> np.ndarray:
    mask = _flagged(table)
    for status in HELD:
        mask = mask | table.word("status", status)
    return mask


def _usable(table: Table) -> np.ndarray:
    """The sides whose market is a market to measure against, of a run that isn't held: not a thin
    market's, whose chance is one or two books'; not a one-sided one's, whose chance still has the
    vig in; and not a pre-tip run's without its starters. The model's own flags leave all three
    out, so a rule set beside them does too."""
    mask: np.ndarray = ~(
        table.columns["is_thin"] | table.columns["is_one_sided"] | table.columns["starters_unconfirmed"]
    )
    return mask


def _unheld(table: Table) -> np.ndarray:
    """The sides the pricer doesn't hold for a large gap or a moved market. Both are holds on a
    side that would otherwise be flagged, so they are read from its status."""
    mask: np.ndarray = ~(table.word("status", LARGE_GAP) | table.word("status", MARKET_MOVED))
    return mask


def _blend_beats(margin: float, held: bool = False) -> Callable[[Table], np.ndarray]:
    def rule(table: Table) -> np.ndarray:
        gap = np.nan_to_num(table.blend_gap, nan=-1.0)
        mask: np.ndarray = _usable(table) & ((gap > 0) if margin == 0 else (gap >= margin - 1e-12))
        return mask & _unheld(table) if held else mask

    return rule


def _off_market_agreed(table: Table) -> np.ndarray:
    mask: np.ndarray = table.columns["is_off_market"] & (table.model_gap > 0) & _usable(table)
    return mask


RULES: dict[str, Callable[[Table], np.ndarray]] = {
    # The pricer's rule, as it stood when the run was priced. Since 2026-12-21 that is the blend
    # at the line taken beating the best price's break-even by the flag's margin and its sampling
    # error, with nothing holding it back, in the markets with a blend weight. Before, it was the
    # model's own chance, in every market.
    "flagged": _flagged,
    # The same without the holds: every side that would be flagged.
    "candidates": _candidates,
    # The blend of model and market beats the best price's break-even, by nothing and by one, two
    # and three points. Only the markets with a blend weight have one. These are the blend as it
    # is: no margin for the simulated games' sampling error, and no hold on a large gap. They are
    # the margins the flag's own was chosen among, and stay to show what the others would do. The blend
    # moves by its weight times what the model's chance moves, so at a weight of 0.2 and 2,000
    # simulated games its sampling error is about a quarter of a point: the row at the break-even
    # itself bets on that noise, and is there as the floor the others are read against.
    "blend_above_break_even": _blend_beats(0.0),
    "blend_by_1": _blend_beats(0.01),
    "blend_by_2": _blend_beats(0.02),
    "blend_by_3": _blend_beats(0.03),
    # The same three with the pricer's holds on a large gap and a moved market kept, which is the
    # footing the flagged bets stand on: a model far from the market pulls its blend over any of
    # these margins too.
    "blend_by_1_unheld": _blend_beats(0.01, held=True),
    "blend_by_2_unheld": _blend_beats(0.02, held=True),
    "blend_by_3_unheld": _blend_beats(0.03, held=True),
    # Prices off the market: the ones the model agrees with, where the market is one to measure
    # against and the run isn't held; the flagged ones; and the flagged bets without them.
    "off_market_model_agrees": _off_market_agreed,
    "off_market_flagged": lambda table: _flagged(table) & table.columns["is_off_market"],
    "flagged_on_market": lambda table: _flagged(table) & ~table.columns["is_off_market"],
}


def segments(table: Table) -> list[tuple[str, np.ndarray]]:
    """The segments a table's bets are scored in, each with its rows, in a stated order.

    Each way of choosing bets (``RULES``) over everything, by group and by cutoff and group. Then,
    by cutoff, each status over everything and by group, and each market's flagged bets and all of
    its bets. A segment with no bet is left out. Live runs whose inputs were out of date are scored
    apart, under ``stale``, and in nothing else.
    """
    fresh = ~table.columns["stale"]
    found: list[tuple[str, np.ndarray]] = []

    def add(name: str, mask: np.ndarray) -> None:
        if mask.any():
            found.append((name, mask))

    group_masks = {group: table.group(group) for group in GROUPS}
    cutoff_masks = {cutoff: table.word("cutoff", cutoff) for cutoff in RUNS}
    for rule, chosen in RULES.items():
        mine = chosen(table) & fresh
        add(f"rule={rule}", mine)
        for group, in_group in group_masks.items():
            add(f"rule={rule}|group={group}", mine & in_group)
        for cutoff, at_cutoff in cutoff_masks.items():
            add(f"rule={rule}|cutoff={cutoff}", mine & at_cutoff)
            for group, in_group in group_masks.items():
                add(f"rule={rule}|cutoff={cutoff}|group={group}", mine & at_cutoff & in_group)
    for cutoff, at_cutoff in cutoff_masks.items():
        for status in STATUSES:
            mine = table.word("status", status) & at_cutoff & fresh
            add(f"cutoff={cutoff}|status={status}", mine)
            for group, in_group in group_masks.items():
                add(f"cutoff={cutoff}|group={group}|status={status}", mine & in_group)
        flagged = _flagged(table) & at_cutoff & fresh
        for market_key in table.market_keys:
            of_market = table.market(market_key)
            add(f"cutoff={cutoff}|market={market_key}|status={FLAGGED}", flagged & of_market)
            add(f"cutoff={cutoff}|market={market_key}", at_cutoff & of_market & fresh)
    add("stale", ~fresh)
    add("stale|rule=flagged", ~fresh & _flagged(table))
    return found


@dataclass(frozen=True)
class Score:
    """One row of output.backtest_scores: a segment's metric, how many bets it is of, and the
    middle 90 percent of it over resamples of the game dates."""

    segment: str
    metric: str
    value: float
    n: int
    low: float | None = None
    high: float | None = None


def scores_of(table: Table, *, resamples: int = RESAMPLES, seed: int = SEED) -> list[Score]:
    """Every segment's scores, as rows: its closing line value (``clv``), on how many dates
    (``clv_dates``) and, on two dates or more, the share of resamples above zero
    (``clv_above_zero``); the profit of one unit (``roi``); the share won of the bets that didn't
    push (``win_rate``, with those as its count); the model's mean edge over the break-even
    (``model_edge``); and the void bets (``void``)."""
    return segment_scores(table, segments(table), resamples=resamples, seed=seed)


def segment_scores(
    table: Table,
    named: Iterable[tuple[str, np.ndarray]],
    *,
    resamples: int = RESAMPLES,
    seed: int = SEED,
) -> list[Score]:
    """The scores of some segments of a table, each a name and the rows it is of, as ``scores_of``
    gives those of all of them."""
    found: list[Score] = []
    for name, mask in named:
        one = summarize(table, mask, resamples=resamples, seed=seed)
        if one.clv is not None:
            found.append(Score(name, "clv", one.clv, one.closes, one.clv_low, one.clv_high))
            found.append(Score(name, "clv_dates", float(one.clv_dates), one.closes))
        if one.clv_above is not None:
            found.append(Score(name, "clv_above_zero", one.clv_above, one.closes))
        if one.roi is not None:
            found.append(Score(name, "roi", one.roi, one.settled, one.roi_low, one.roi_high))
        if one.won is not None:
            found.append(Score(name, "win_rate", one.won, one.decided))
        if one.edge is not None:
            found.append(Score(name, "model_edge", one.edge, one.bets))
        if one.void:
            found.append(Score(name, "void", float(one.void), one.void))
    return found
