"""The market as a reference: the closing spread and total of each game.

The design scores margins and totals against the closing line as well as against results, and calls
matching it a strong result. The closing line isn't a projector: nothing knew it at the cutoff. It is
read after the walk, as the results are, and set against the same games.

**The market's line** is the line that most books posted in the game's closing snapshot, which is the
first step of the design's market probability. Where two lines are posted by equally many books, it
is their average. When the pricer builds ``market.consensus`` this reads that instead.
"""

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence

import duckdb

from swish.backtest import queries
from swish.backtest.scoring import Scored
from swish.backtest.walk import MARGIN, TOTAL

_TARGET_OF = {"spreads": MARGIN, "totals": TOTAL}


def closing_lines(db: duckdb.DuckDBPyConnection, game_ids: Sequence[str]) -> dict[tuple[str, str], float]:
    """The market's closing margin and total for each game that has one, by game and target.

    A spread is the home team's, so a home team favored by 5.5 has a line of -5.5 and a margin of 5.5.
    """
    posted: defaultdict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
    for game_id, market_key, line, books in db.execute(
        queries.CLOSING_GAME_LINES, [list(game_ids)]
    ).fetchall():
        posted[game_id, _TARGET_OF[market_key]].append((books, float(line)))
    found: dict[tuple[str, str], float] = {}
    for (game_id, target), lines in posted.items():
        most = max(books for books, _ in lines)
        line = math.fsum(line for books, line in lines if books == most) / sum(
            books == most for books, _ in lines
        )
        found[game_id, target] = -line + 0.0 if target == MARGIN else line
    return found


def scored_lines(lines: dict[tuple[str, str], float], target: str, scored: Iterable[Scored]) -> list[Scored]:
    """The closing line of one target set against what happened, for each game among ``scored`` that
    has a closing line. ``scored`` gives each game's date and result."""
    by_game = {row.game_id: row for row in scored if row.target == target}
    return [
        Scored(row.game_date, game_id, target, None, None, lines[game_id, target], row.actual)
        for game_id, row in sorted(by_game.items())
        if (game_id, target) in lines
    ]
