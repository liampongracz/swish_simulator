"""The record of a backtest: its row in output.backtest_runs, its scores in output.backtest_scores,
and the file of its bets.

The design is in the Backtest and scoring tab, under "What gets recorded": "every run is logged
whether or not it worked, so the number of attempts behind any result is known."
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.bets import Score, Table, table_from_rows
from swish.backtest.errors import BacktestError
from swish.common import Paths
from swish.db import transaction
from swish.pricer.settle import Market

__all__ = [
    "DEVELOPMENT",
    "HOLDOUT",
    "LIVE",
    "MARKET",
    "BacktestRun",
    "check_tables",
    "read_bets",
    "read_rows",
    "record",
    "relative",
    "write_bets",
    "write_rows",
]

DEVELOPMENT, HOLDOUT, LIVE = "development", "holdout", "live"
MARKET = "market"
AS_KNOWN = "as_known"


@dataclass(frozen=True)
class BacktestRun:
    """One row of output.backtest_runs."""

    backtest_run_id: str
    description: str
    start_date: date
    end_date: date
    split: str
    created_at: datetime
    cutoff_rule: str | None = None
    layers: Mapping[str, Any] | None = None
    hypothesis: str | None = None
    level: str = MARKET
    roster_mode: str = AS_KNOWN
    feature_set_id: str | None = None
    n_sims: int | None = None
    reference_run_id: str | None = None
    scores_path: str | None = None
    verdict: str | None = None
    code_commit: str | None = None


def check_tables(db: duckdb.DuckDBPyConnection) -> None:
    """Raises BacktestError where the database has no tables to record a backtest in, so that a
    long run finds out before it starts and not as it ends."""
    found = db.execute(queries.BACKTEST_TABLES).fetchone()
    if found is None or found[0] < 2:
        raise BacktestError(
            "This database has no output.backtest_runs to record the run in. Run `swish db migrate`, "
            "or pass --no-record."
        )


def record(db: duckdb.DuckDBPyConnection, run: BacktestRun, scores: Sequence[Score]) -> None:
    """Write a backtest's row and its scores, in place of what the same ID had."""
    values = [
        run.backtest_run_id, run.description, run.start_date, run.end_date, run.cutoff_rule,
        None if run.layers is None else json.dumps(run.layers, sort_keys=True, default=str),
        run.hypothesis, run.level, run.split, run.roster_mode, run.feature_set_id, run.n_sims,
        run.reference_run_id, run.scores_path, run.verdict, run.code_commit, run.created_at,
    ]  # fmt: skip
    with transaction(db):
        db.execute(queries.DELETE_BACKTEST_SCORES, [run.backtest_run_id])
        db.execute(queries.DELETE_BACKTEST_RUN, [run.backtest_run_id])
        db.execute(queries.INSERT_BACKTEST_RUN, values)
        if scores:
            db.execute(
                queries.INSERT_BACKTEST_SCORES,
                [
                    run.backtest_run_id,
                    [score.segment for score in scores],
                    [score.metric for score in scores],
                    [score.value for score in scores],
                    [score.n for score in scores],
                    [score.low for score in scores],
                    [score.high for score in scores],
                ],
            )


def relative(paths: Paths, file: Path) -> str:
    """A file's path below the data folder, as the schema keeps file paths."""
    try:
        return str(file.resolve().relative_to(paths.data.resolve()))
    except ValueError:
        return str(file)


def write_rows(rows: Mapping[str, np.ndarray], file: Path) -> None:
    """Write columns of the same length to a Parquet file, whole or not at all. A NaN is written as
    a missing value, and a column of days as dates."""
    # DuckDB reads a dictionary of arrays under the name the statement gives it, a column for each,
    # and takes a day only as a time.
    rows = {
        name: column.astype("datetime64[us]") if column.dtype.kind == "M" else column
        for name, column in rows.items()
    }
    dates = [name for name, column in rows.items() if column.dtype.kind == "M"]
    partial = file.with_name(file.name + ".partial")
    with duckdb.connect() as scratch:
        scratch.execute(queries.write_rows(str(partial), dates))
    partial.replace(file)


def read_rows(file: Path) -> dict[str, np.ndarray]:
    """Read back the columns of a file ``write_rows`` wrote: a missing number is NaN again, and a
    date a day."""
    with duckdb.connect() as scratch:
        found = scratch.execute(queries.READ_ROWS, [str(file)]).fetchnumpy()
    columns: dict[str, np.ndarray] = {}
    for name, read in found.items():
        column = np.asarray(read)
        if isinstance(read, np.ma.MaskedArray):
            # A missing number is NaN again. The other columns are written with none missing.
            column = (
                np.ma.filled(read.astype(float), np.nan) if read.dtype.kind == "f" else np.ma.filled(read)
            )
        columns[name] = column.astype("datetime64[D]") if column.dtype.kind == "M" else column
    return columns


def write_bets(table: Table, file: Path) -> None:
    """Write a table of bets to a Parquet file, every word spelled out."""
    write_rows(table.rows(), file)


def read_bets(file: Path, markets: Mapping[str, Market], book_keys: Sequence[str]) -> Table:
    """Read back a file of bets ``write_bets`` wrote."""
    return table_from_rows(read_rows(file), markets, book_keys)
