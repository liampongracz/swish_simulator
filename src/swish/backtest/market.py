"""The market as a reference: the closing line of each game and of each player's props.

The design scores margins and totals against the closing line as well as against results, and calls
matching it a strong result, and scores the props by log loss against the closing line's. The
closing line isn't a projector: nothing knew it at the cutoff. It is read after the walk, as the
results are, and set against the same games.

**The market's line and chance** are the pricer's (``swish.pricer.consensus``), read from
``market.consensus`` at the game's closing snapshots: the line most books posted, with each book's
vig taken off and the median taken across books. A game whose close the pricer hasn't read, as in a
working copy made before ``swish pricer consensus --all``, has its spread and total counted from
``market.odds`` instead: the line most books posted, or the average of two posted by equally many.
"""

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import duckdb

from swish.backtest import queries
from swish.backtest.scoring import Scored
from swish.backtest.walk import MARGIN, TOTAL
from swish.common import PricerSettings
from swish.pricer.compare import market_prob_of
from swish.pricer.consensus import ConsensusRow
from swish.pricer.settle import Market
from swish.pricer.store import market_data

__all__ = ["Closing", "closing_lines", "closing_markets", "scored_lines"]

_TARGET_OF = {"spreads": MARGIN, "totals": TOTAL}


@dataclass(frozen=True)
class Closing:
    """One market at the close: the first side (home, over or yes) of a game line or a player's
    standard prop, its line, the market's chance of it with the vig taken off, as the pricer's
    settings choose (``swish.pricer.compare.market_prob_of``), and whether fewer than the pricer's
    ``min_books`` posted both sides at the line."""

    market: Market
    player_id: int | None
    outcome: str
    line: float | None
    chance: float
    is_thin: bool = False


def _consensus_rows(db: duckdb.DuckDBPyConnection, game_ids: Sequence[str]) -> list[tuple[str, ConsensusRow]]:
    found = []
    for game_id, *row in db.execute(queries.CLOSING_CONSENSUS, [list(game_ids)]).fetchall():
        snapshot_id, market_key, player_id, outcome, line, prob, power, books, vig, thin, one_sided = row
        found.append(
            (
                str(game_id),
                ConsensusRow(
                    int(snapshot_id),
                    market_key,
                    None if player_id is None else int(player_id),
                    outcome,
                    None if line is None else float(line),
                    float(prob),
                    None if power is None else float(power),
                    int(books),
                    None if vig is None else float(vig),
                    bool(thin),
                    bool(one_sided),
                ),
            )
        )
    return found


def closing_markets(
    db: duckdb.DuckDBPyConnection, game_ids: Sequence[str], config: PricerSettings
) -> dict[str, list[Closing]]:
    """By game, each game line and standard prop the pricer read at its close."""
    markets = market_data(db).markets
    found: defaultdict[str, list[Closing]] = defaultdict(list)
    for game_id, row in _consensus_rows(db, game_ids):
        market = markets.get(row.market_key)
        if market is None:
            continue
        chance = market_prob_of(row, market, config)
        found[game_id].append(Closing(market, row.player_id, row.outcome, row.line, chance, row.is_thin))
    return dict(found)


def _counted_lines(db: duckdb.DuckDBPyConnection, game_ids: Sequence[str]) -> dict[tuple[str, str], float]:
    """The closing spread and total of each game counted from the books' own prices: the line most
    books posted, or the average of two posted by equally many."""
    posted: defaultdict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
    for game_id, market_key, line, books in db.execute(
        queries.CLOSING_GAME_LINES, [list(game_ids)]
    ).fetchall():
        posted[game_id, _TARGET_OF[market_key]].append((books, float(line)))
    found: dict[tuple[str, str], float] = {}
    for (game_id, target), lines in posted.items():
        most = max(books for books, _ in lines)
        found[game_id, target] = math.fsum(line for books, line in lines if books == most) / sum(
            books == most for books, _ in lines
        )
    return found


def closing_lines(db: duckdb.DuckDBPyConnection, game_ids: Sequence[str]) -> dict[tuple[str, str], float]:
    """The market's closing margin and total for each game that has one, by game and target: the
    pricer's line where it read the close, else the line counted from the books' prices.

    A spread is the home team's, so a home team favored by 5.5 has a line of -5.5 and a margin of 5.5.
    """
    lines = _counted_lines(db, game_ids)
    for game_id, row in _consensus_rows(db, game_ids):
        if row.market_key in _TARGET_OF and row.line is not None:
            lines[game_id, _TARGET_OF[row.market_key]] = row.line
    return {
        (game_id, target): -line + 0.0 if target == MARGIN else line
        for (game_id, target), line in lines.items()
    }


def scored_lines(lines: dict[tuple[str, str], float], target: str, scored: Iterable[Scored]) -> list[Scored]:
    """The closing line of one target set against what happened, for each game among ``scored`` that
    has a closing line. ``scored`` gives each game's date and result."""
    by_game = {row.game_id: row for row in scored if row.target == target}
    return [
        Scored(row.game_date, game_id, target, None, None, lines[game_id, target], row.actual)
        for game_id, row in sorted(by_game.items())
        if (game_id, target) in lines
    ]
