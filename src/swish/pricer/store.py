"""What the pricer reads from the database and writes to it.

Everything here takes an open connection, so a caller keeps its visit short and does the arithmetic
outside it (``swish.pricer.price``). Each write replaces what it writes whole, inside one
transaction: a snapshot's consensus, a run's summaries, a run's edges against some snapshots.
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

from swish.common import Paths, PricerSettings
from swish.db import transaction
from swish.pricer import queries
from swish.pricer.compare import Edge
from swish.pricer.consensus import Book, ConsensusRow, Price
from swish.pricer.settle import Market
from swish.pricer.summarize import LinePrice, Projection
from swish.simulator.record import RunRecord

__all__ = [
    "MarketData",
    "Snapshot",
    "already_read",
    "closing_snapshots",
    "confirmed_teams",
    "latest_snapshots",
    "market_data",
    "priced_snapshots",
    "pricer_version",
    "read_consensus",
    "read_odds",
    "read_run",
    "reference_snapshots",
    "register_pricer",
    "slot_snapshots",
    "snapshots",
    "snapshots_from",
    "stored_lines",
    "with_consensus",
    "without_consensus",
    "write_consensus",
    "write_edges",
    "write_market_projections",
    "write_projections",
    "write_run",
]


@dataclass(frozen=True)
class MarketData:
    """The seed tables the pricer reads: every market and every book, by key."""

    markets: dict[str, Market]
    books: dict[str, Book]


@dataclass(frozen=True)
class Snapshot:
    """One row of market.odds_snapshots, as the pricer reads it."""

    snapshot_id: int
    game_id: str
    market_set: str
    snapshot_at: datetime
    slot_at: datetime | None
    snapshot_label: str
    is_late_close: bool


def _utc(db: duckdb.DuckDBPyConnection) -> None:
    db.execute(queries.SET_UTC)


def market_data(db: duckdb.DuckDBPyConnection) -> MarketData:
    markets = {row[0]: Market(*row) for row in db.execute(queries.MARKETS).fetchall()}
    books = {row[0]: Book(row[0], bool(row[1]), bool(row[2])) for row in db.execute(queries.BOOKS).fetchall()}
    return MarketData(markets, books)


def snapshots(db: duckdb.DuckDBPyConnection, snapshot_ids: Iterable[int]) -> list[Snapshot]:
    _utc(db)
    return [Snapshot(*row) for row in db.execute(queries.SNAPSHOTS, [list(snapshot_ids)]).fetchall()]


def read_odds(db: duckdb.DuckDBPyConnection, snapshot_ids: Iterable[int]) -> list[Price]:
    _utc(db)
    rows = db.execute(queries.ODDS, [list(snapshot_ids)]).fetchall()
    return [
        Price(
            int(snapshot_id),
            book_key,
            market_key,
            None if player_id is None else int(player_id),
            outcome,
            None if line is None else float(line),
            float(price),
            updated,
        )
        for snapshot_id, book_key, market_key, player_id, outcome, line, price, updated in rows
    ]


def _ids(db: duckdb.DuckDBPyConnection, statement: str, parameters: Sequence[Any]) -> list[int]:
    _utc(db)
    return [int(snapshot_id) for (snapshot_id,) in db.execute(statement, list(parameters)).fetchall()]


def slot_snapshots(db: duckdb.DuckDBPyConnection, game_id: str, slot_at: datetime) -> list[int]:
    """A game's snapshots made for one time, game lines and props."""
    return _ids(db, queries.SLOT_SNAPSHOTS, [game_id, slot_at])


def reference_snapshots(
    db: duckdb.DuckDBPyConnection, game_id: str, slot_at: datetime, until: datetime
) -> list[int]:
    """A game's snapshots whose pricing decides the flags of a run priced at a time: of each market
    set, the first pull made for that time or after it up to ``until``, a close only where made for
    the time itself."""
    return _ids(db, queries.REFERENCE_SNAPSHOTS, [game_id, slot_at, until, slot_at])


def closing_snapshots(db: duckdb.DuckDBPyConnection, game_id: str) -> list[int]:
    return _ids(db, queries.CLOSING_SNAPSHOTS, [game_id])


def snapshots_from(db: duckdb.DuckDBPyConnection, game_id: str, since: datetime) -> list[int]:
    return _ids(db, queries.SNAPSHOTS_FROM, [game_id, since])


def without_consensus(db: duckdb.DuckDBPyConnection, since: datetime | None) -> list[int]:
    """The snapshots with prices not read yet, taken since a time, or of any age where it is None."""
    return _ids(db, queries.WITHOUT_CONSENSUS, [since, since])


def read_consensus(db: duckdb.DuckDBPyConnection, snapshot_ids: Iterable[int]) -> list[ConsensusRow]:
    rows = db.execute(queries.CONSENSUS, [list(snapshot_ids)]).fetchall()
    return [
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
        )
        for snapshot_id, market_key, player_id, outcome, line, prob, power, books, vig, thin, one_sided in (
            rows
        )
    ]


def _columns(rows: Sequence[Sequence[Any]], width: int) -> list[list[Any]]:
    if not rows:
        return [[] for _ in range(width)]
    return [list(column) for column in zip(*rows, strict=True)]


def write_consensus(
    db: duckdb.DuckDBPyConnection,
    snapshot_ids: Sequence[int],
    rows: Sequence[ConsensusRow],
    code_commit: str | None,
) -> None:
    """Replace the consensus of some snapshots, and mark each as read, with the rows it gave."""
    values = [
        (
            row.snapshot_id, row.market_key, row.player_id, row.outcome, row.line, row.market_prob,
            row.market_prob_power, row.n_books, row.avg_vig, row.is_thin, row.is_one_sided, code_commit,
        )
        for row in rows
    ]  # fmt: skip
    with transaction(db):
        db.execute(queries.DELETE_CONSENSUS, [list(snapshot_ids)])
        if values:
            db.execute(queries.INSERT_CONSENSUS, _columns(values, 12))
        db.execute(queries.DELETE_READS, [list(snapshot_ids)])
        db.execute(queries.INSERT_READS, [code_commit, list(snapshot_ids)])


def already_read(db: duckdb.DuckDBPyConnection, snapshot_ids: Iterable[int]) -> set[int]:
    """Of some snapshots, those the pricer has read, whether or not they gave it a market."""
    return set(_ids(db, queries.READ_SNAPSHOTS, [list(snapshot_ids)]))


def latest_snapshots(db: duckdb.DuckDBPyConnection, game_id: str, at: datetime) -> list[int]:
    """A game's newest snapshots of each market set taken at or before a time."""
    return _ids(db, queries.LATEST_SNAPSHOTS, [game_id, at])


def with_consensus(db: duckdb.DuckDBPyConnection, snapshot_ids: Iterable[int]) -> set[int]:
    """Of some snapshots, those the pricer read a market from."""
    return set(_ids(db, queries.WITH_CONSENSUS, [list(snapshot_ids)]))


def confirmed_teams(db: duckdb.DuckDBPyConnection, game_id: str, cutoff_at: datetime) -> set[int]:
    """The teams of a game whose five starters were confirmed at or before a cutoff."""
    _utc(db)
    found = db.execute(queries.CONFIRMED_TEAMS, [game_id, cutoff_at, game_id]).fetchall()
    return {int(team_id) for (team_id,) in found}


def _relative(paths: Paths, sims_path: str | None) -> str | None:
    """A run folder's path below the data folder, as the schema keeps file paths."""
    if sims_path is None:
        return None
    folder = Path(sims_path)
    try:
        return str(folder.resolve().relative_to(paths.data.resolve()))
    except ValueError:
        return str(folder)


def sims_folder(paths: Paths, sims_path: str) -> Path:
    """The folder a stored run's path names."""
    folder = Path(sims_path)
    return folder if folder.is_absolute() else paths.data / folder


def _json(value: dict[str, Any] | None) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True, default=str)


def write_run(db: duckdb.DuckDBPyConnection, paths: Paths, record: RunRecord) -> None:
    """Write a run's row in output.projection_runs from its record, replacing one already there."""
    values = (
        record.run_id, record.game_id, record.run_type, record.cutoff_at, record.run_at,
        record.feature_set_id, json.dumps(record.model_versions, sort_keys=True), list(record.override_ids),
        record.n_sims, record.seed, _relative(paths, record.sims_path), record.backtest_run_id, record.stage,
        record.base_run_id, record.context_hash, record.code_commit, record.runtime_seconds,
        record.checks_passed, json.dumps(record.checks, sort_keys=True, default=str), record.cutoff_label,
        record.request_id, _json(record.stale_inputs),
    )  # fmt: skip
    with transaction(db):
        db.execute(queries.DELETE_RUN, [record.run_id])
        db.execute(queries.INSERT_RUN, list(values))


def read_run(db: duckdb.DuckDBPyConnection, run_id: str) -> RunRecord | None:
    """A run's record from its row, or None where there is none."""
    _utc(db)
    found = db.execute(queries.RUN, [run_id]).fetchone()
    if found is None:
        return None
    row = dict(zip(queries.RUN_COLUMNS, found, strict=True))
    for name in ("model_versions", "checks", "stale_inputs"):
        if isinstance(row[name], str):
            row[name] = json.loads(row[name])
    row["model_versions"] = row["model_versions"] or {}
    row["checks"] = row["checks"] or {}
    row["override_ids"] = tuple(row["override_ids"] or ())
    return RunRecord(**row)


def write_projections(db: duckdb.DuckDBPyConnection, run_id: str, rows: Sequence[Projection]) -> None:
    values = [
        (
            run_id, row.entity_type, row.entity_id, row.stat_name, row.period, row.summary.mean,
            row.summary.sd, row.summary.p10, row.summary.p25, row.summary.p50, row.summary.p75,
            row.summary.p90, row.p_plays, row.is_bimodal,
        )
        for row in rows
    ]  # fmt: skip
    with transaction(db):
        db.execute(queries.DELETE_PROJECTIONS, [run_id])
        if values:
            db.execute(queries.INSERT_PROJECTIONS, _columns(values, 14))


def stored_lines(
    db: duckdb.DuckDBPyConnection, run_id: str
) -> set[tuple[str, int | None, str, float | None]]:
    """The lines a run already has priced in output.market_projections."""
    return {
        (
            market_key,
            None if player_id is None else int(player_id),
            outcome,
            None if line is None else float(line),
        )
        for market_key, player_id, outcome, line in db.execute(
            queries.MARKET_PROJECTION_KEYS, [run_id]
        ).fetchall()
    }


def write_market_projections(
    db: duckdb.DuckDBPyConnection, run_id: str, lines: Sequence[LinePrice], replace: bool = True
) -> None:
    """Write a run's priced lines: all of them in place of what it had, or with ``replace`` false,
    the ones it doesn't have yet."""
    held = set() if replace else stored_lines(db, run_id)
    values = [
        (
            run_id, one.market_key, one.player_id, one.outcome, one.line, one.model_prob, one.push_prob,
            one.shares.fair_american, one.shares.games,
        )
        for one in lines
        if (one.market_key, one.player_id, one.outcome, one.line) not in held
    ]  # fmt: skip
    with transaction(db):
        if replace:
            db.execute(queries.DELETE_MARKET_PROJECTIONS, [run_id])
        if values:
            db.execute(queries.INSERT_MARKET_PROJECTIONS, _columns(values, 9))


def priced_snapshots(db: duckdb.DuckDBPyConnection, run_id: str) -> set[int]:
    """The snapshots a run has edges against."""
    return {int(snapshot_id) for (snapshot_id,) in db.execute(queries.PRICED_SNAPSHOTS, [run_id]).fetchall()}


def write_edges(
    db: duckdb.DuckDBPyConnection,
    run_id: str,
    snapshot_ids: Sequence[int],
    edges: Sequence[Edge],
    priced_at: datetime,
    code_commit: str | None,
) -> None:
    """Replace a run's edges against some snapshots."""
    values = [
        (
            run_id, edge.snapshot_id, edge.market_key, edge.player_id, edge.outcome, edge.line,
            edge.model_prob, edge.market_prob, edge.edge, edge.blend_prob, edge.best_book_key, edge.best_line,
            edge.best_price_decimal, edge.best_model_prob, edge.prob_se, edge.ev, edge.is_off_market,
            edge.status, priced_at, code_commit, edge.best_blend_prob, edge.blend_ev,
        )
        for edge in edges
    ]  # fmt: skip
    with transaction(db):
        db.execute(queries.DELETE_EDGES, [run_id, list(snapshot_ids)])
        if values:
            db.execute(queries.INSERT_EDGES, _columns(values, 22))


def pricer_version(config: PricerSettings) -> str:
    """The pricer's model version: pricer_ and a hash of its settings, so a changed threshold is a
    new version that runs can point at."""
    text = json.dumps(config.model_dump(mode="json"), sort_keys=True)
    return f"pricer_{hashlib.sha256(text.encode()).hexdigest()[:12]}"


def register_pricer(
    db: duckdb.DuckDBPyConnection, config: PricerSettings, code_commit: str | None, now: datetime
) -> str:
    """Add the pricer's settings to model.model_versions the first time they are used, and give
    their ID."""
    version = pricer_version(config)
    if db.execute(queries.MODEL_VERSION_EXISTS, [version]).fetchone() is None:
        db.execute(
            queries.INSERT_MODEL_VERSION,
            [version, code_commit, json.dumps(config.model_dump(mode="json"), sort_keys=True), now],
        )
    return version
