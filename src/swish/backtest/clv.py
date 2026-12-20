"""What the bets are scored from, read from the database: each game's close, what happened in it,
and how results have fallen around closing lines.

The arithmetic is in ``swish.backtest.bets``, which reads nothing. These are read after a walk has
made its projections, as every result is: nothing here is known at a cutoff.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date

import duckdb

from swish.backtest import queries
from swish.backtest.bets import Around, Results, closes_of, player_line
from swish.pricer.consensus import ConsensusRow
from swish.pricer.model import side_of
from swish.pricer.settle import Market
from swish.pricer.stats import MINUTES

__all__ = ["BATCH", "around_rows", "games_through", "read_around", "read_closes", "read_results"]

# How many games' closes are read at a time.
BATCH = 500

_NO_LINE = ("moneyline", "player_yes_no")


def _consensus(row: Sequence) -> ConsensusRow:
    snapshot_id, market_key, player_id, outcome, line, prob, power, books, vig, thin, one_sided = row
    return ConsensusRow(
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
    )


def read_closes(
    db: duckdb.DuckDBPyConnection, game_ids: Sequence[str]
) -> dict[str, dict[tuple[str, int | None], list[ConsensusRow]]]:
    """Each game's close as the pricer read it: by game, then by market and player, every side and
    line of its closing snapshots. A game whose close was late, or that the pricer hasn't read, has
    none."""
    found = db.execute(queries.CLOSING_VIEW, [list(game_ids)]).fetchall()
    return closes_of((str(game_id), _consensus(row)) for game_id, *row in found)


def read_results(db: duckdb.DuckDBPyConnection, game_ids: Sequence[str]) -> dict[str, Results]:
    """What happened in each of the games named that has a final score: the margin, the total and
    every player who played."""
    players: defaultdict[str, dict[int, dict[str, float]]] = defaultdict(dict)
    for game_id, player_id, seconds, *counts in db.execute(queries.PLAYER_LINES, [list(game_ids)]).fetchall():
        # His minutes go with his line, for the projections. No market settles on them.
        players[game_id][int(player_id)] = {**player_line(counts), MINUTES: float(seconds) / 60}
    return {
        game_id: Results(float(home - away), float(home + away), players.get(game_id, {}))
        for game_id, home, away in db.execute(queries.FINAL_SCORES, [list(game_ids)]).fetchall()
    }


def games_through(db: duckdb.DuckDBPyConnection, through: date) -> list[str]:
    """Every finished game up to a date, of any season type."""
    return [str(game_id) for (game_id,) in db.execute(queries.GAMES_THROUGH, [through]).fetchall()]


def around_rows(
    db: duckdb.DuckDBPyConnection, game_ids: Sequence[str], markets: Mapping[str, Market]
) -> list[tuple[str, float, float]]:
    """For some games, each game line and standard prop with a line that the pricer read at the
    close with both sides posted: the market, the first side's line on the number it settles on,
    and what that number came to. A thin close is among them: its chance is one or two books', but
    its line is still a line the market closed at."""
    results = read_results(db, game_ids)
    rows: list[tuple[str, float, float]] = []
    for game_id, *row in db.execute(queries.CLOSING_CONSENSUS, [list(game_ids)]).fetchall():
        close = _consensus(row)
        market = markets.get(close.market_key)
        happened = results.get(str(game_id))
        if market is None or happened is None or market.settle_rule in _NO_LINE or close.line is None:
            continue
        value, void = happened.value(market, close.player_id)
        if void or value is None:
            continue
        _, at = side_of(market, close.outcome, close.line)
        rows.append((close.market_key, at, value))
    return rows


def read_around(
    db: duckdb.DuckDBPyConnection, through: date, markets: Mapping[str, Market], batch: int = BATCH
) -> Around:
    """How results have fallen around closing lines, from every finished game up to a date
    (``around_rows``), read ``batch`` games at a time."""
    game_ids = games_through(db, through)
    rows: list[tuple[str, float, float]] = []
    for start in range(0, len(game_ids), batch):
        rows.extend(around_rows(db, game_ids[start : start + batch], markets))
    return Around(rows)
