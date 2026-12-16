"""A run priced: its summaries written, and its edges against the snapshots it is priced by.

The design is in the Pricer tab, under "When it runs", and the Backtest and scoring tab, under
"Cutoff times". What was chosen is in docs/decisions/2026-12-16-the-pricer.md.

``price_run`` is the last step of a projection run, and the backtest calls it too:

1. The run's row goes in output.projection_runs, from its record.
2. **Which snapshots.** A morning or afternoon run is priced against the snapshots made
   ``price_lag_minutes`` after its cutoff, and that pricing decides its flags. The snapshots made for
   the cutoff itself are priced beside them for comparison, as ``scoring_only``. A pre-tip run is
   priced against the snapshots made for its cutoff, and a run made at no slot, such as a news run,
   against each market set's newest snapshot at or before its cutoff. A what-if run is priced against
   the snapshots of the run it is compared with. Where the game has a close, the run is priced
   against it too: for a backtest run only for scoring.
3. **Summaries.** Part 1 (``swish.pricer.summarize``) on the simulated games, with the lines every
   snapshot posts, checked (``swish.pricer.checks``) with the market's view. A pricing that fails a
   check is logged and nothing of it is written, market.consensus included.
4. **Edges.** Part 3 (``swish.pricer.compare``) for each snapshot. A pre-tip run whose starters
   weren't confirmed at its cutoff holds its flags back. A stage 1 run flags no prop, and nor does a
   run with no props pulled at its time.

``reprice`` is part 3 again for a stored run and later snapshots, from the simulated games kept in
its folder: nothing is simulated (build step P4). A snapshot after the one the run was priced against
is held back as ``market_moved`` where the market has moved since. ``update`` is what runs when odds
are loaded: the consensus of every new snapshot, and the newest live run of each of its games priced
against it.
"""

import logging
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import duckdb

from swish.common import Paths, PricerSettings
from swish.pricer import queries, store
from swish.pricer.checks import PricingCheck, check_market, check_projections, check_shares, failed
from swish.pricer.compare import Edge, Held, compare
from swish.pricer.consensus import ConsensusRow, DropReport, Quote, Read, read_market
from swish.pricer.errors import PricerError
from swish.pricer.model import Model
from swish.pricer.store import MarketData, Snapshot
from swish.pricer.summarize import priced_lines, projections
from swish.simulator.files import read_simulations
from swish.simulator.output import Simulations
from swish.simulator.record import BACKTEST, BASELINE, RunRecord

__all__ = [
    "LAGGED",
    "Priced",
    "Updated",
    "build_consensus",
    "price_run",
    "read_snapshots",
    "reference_slot",
    "reprice",
    "update",
]

log = logging.getLogger(__name__)

# The runs priced after their cutoff, as the cutoff and the price decided.
LAGGED = ("morning", "afternoon")
PRE_TIP = "pre_tip"


@dataclass
class Priced:
    """What one pricing of a run wrote: how many summaries and lines, and its edges by snapshot and
    status. ``failed`` holds the checks it failed, in which case nothing was written."""

    run_id: str
    projections: int = 0
    lines: int = 0
    edges: dict[int, Counter[str]] = field(default_factory=dict)
    failed: list[PricingCheck] = field(default_factory=list)


def reference_slot(record: RunRecord, config: PricerSettings) -> datetime:
    """The time of the snapshots whose pricing decides a run's flags."""
    if record.cutoff_label in LAGGED:
        return record.cutoff_at + timedelta(minutes=config.price_lag_minutes)
    return record.cutoff_at


def read_snapshots(
    db: duckdb.DuckDBPyConnection, snapshot_ids: Sequence[int], data: MarketData, config: PricerSettings
) -> tuple[Read, list[Snapshot]]:
    """Some snapshots' market, read from their odds."""
    found = store.snapshots(db, snapshot_ids)
    times = {one.snapshot_id: one.snapshot_at for one in found}
    return read_market(store.read_odds(db, snapshot_ids), data.markets, data.books, times, config), found


def build_consensus(
    db: duckdb.DuckDBPyConnection,
    snapshot_ids: Sequence[int],
    data: MarketData,
    config: PricerSettings,
    code_commit: str | None,
    batch: int = 200,
) -> DropReport:
    """Read some snapshots' market and write it to market.consensus, a batch of snapshots at a time.
    Raises PricerError where a book's no-vig probabilities don't sum to one."""
    report = DropReport()
    for start in range(0, len(snapshot_ids), batch):
        some = list(snapshot_ids[start : start + batch])
        read, _ = read_snapshots(db, some, data, config)
        broken = failed(check_market(read.quotes))
        if broken:
            raise PricerError(
                f"The market of snapshots {some[0]} to {some[-1]} fails its check: {broken[0].broken[:3]}"
            )
        store.write_consensus(db, some, read.rows, code_commit)
        report.merge(read.report)
    return report


def _posted(quotes: Iterable[Quote]) -> dict[tuple[str, int | None], list[float | None]]:
    """The lines the books post, by market and player, one entry for each book."""
    found: dict[tuple[str, int | None], list[float | None]] = defaultdict(list)
    for quote in quotes:
        found[quote.market_key, quote.player_id].append(quote.line)
    return found


@dataclass(frozen=True)
class _Snapshots:
    """A run's snapshots: those made for its cutoff, for its pricing time, and its close."""

    cutoff: list[int]
    reference: list[int]
    closing: list[int]
    later: list[int]

    @property
    def every(self) -> list[int]:
        return sorted({*self.cutoff, *self.reference, *self.closing, *self.later})


def _held(
    record: RunRecord,
    snapshot: Snapshot,
    chosen: _Snapshots,
    reference: Mapping[str, list[ConsensusRow]],
    has_props: bool,
    starters_unconfirmed: bool,
) -> Held:
    if snapshot.snapshot_id in chosen.reference:
        then: Sequence[ConsensusRow] = ()
        scoring_only = False
    elif snapshot.snapshot_id in chosen.cutoff:
        then, scoring_only = (), True
    else:
        then = reference.get(snapshot.market_set, [])
        scoring_only = record.run_type == BACKTEST and snapshot.snapshot_id in chosen.closing
    return Held(
        scoring_only=scoring_only,
        props_scoring_only=record.stage == BASELINE or not has_props,
        starters_unconfirmed=starters_unconfirmed,
        reference=then,
    )


def _starters_unconfirmed(db: duckdb.DuckDBPyConnection, record: RunRecord) -> bool:
    return (
        record.cutoff_label == PRE_TIP
        and len(store.confirmed_teams(db, record.game_id, record.cutoff_at)) < 2
    )


def _edges(
    db: duckdb.DuckDBPyConnection,
    record: RunRecord,
    model: Model,
    read: Read,
    found: Sequence[Snapshot],
    chosen: _Snapshots,
    data: MarketData,
    config: PricerSettings,
) -> dict[int, list[Edge]]:
    found_ids = {snapshot.snapshot_id for snapshot in found}
    wanted = set(chosen.reference)
    rows_then = [row for row in read.rows if row.snapshot_id in wanted]
    snapshots_then = [snapshot for snapshot in found if snapshot.snapshot_id in wanted]
    missing = [snapshot_id for snapshot_id in chosen.reference if snapshot_id not in found_ids]
    if missing:
        # The market the run was priced against, as it was stored, and read again only where it
        # never was.
        kept = store.already_read(db, missing)
        rows_then.extend(store.read_consensus(db, kept))
        snapshots_then.extend(store.snapshots(db, kept))
        unread = [snapshot_id for snapshot_id in missing if snapshot_id not in kept]
        if unread:
            earlier, earlier_found = read_snapshots(db, unread, data, config)
            rows_then.extend(earlier.rows)
            snapshots_then.extend(earlier_found)
    set_of = {snapshot.snapshot_id: snapshot.market_set for snapshot in snapshots_then}
    by_set: dict[str, list[ConsensusRow]] = defaultdict(list)
    for row in rows_then:
        by_set[set_of[row.snapshot_id]].append(row)
    has_props = any(snapshot.market_set == "props" for snapshot in snapshots_then)
    unconfirmed = _starters_unconfirmed(db, record)
    edges: dict[int, list[Edge]] = {}
    for snapshot in found:
        held = _held(record, snapshot, chosen, by_set, has_props, unconfirmed)
        rows = [row for row in read.rows if row.snapshot_id == snapshot.snapshot_id]
        quotes = [quote for quote in read.quotes if quote.snapshot_id == snapshot.snapshot_id]
        edges[snapshot.snapshot_id] = compare(model, rows, quotes, data.markets, data.books, config, held)
    return edges


def _chosen(
    db: duckdb.DuckDBPyConnection,
    record: RunRecord,
    config: PricerSettings,
    seen: frozenset[str] = frozenset(),
) -> _Snapshots:
    """The snapshots a run is priced against. A what-if run takes those of the run it is compared
    with, so the difference comes from the change alone. A run at one of the day's cutoffs takes the
    snapshots made for its slot. A run made at no slot, such as a news run, takes each market set's
    newest snapshot at or before its cutoff."""
    if record.base_run_id is not None and record.base_run_id not in seen | {record.run_id}:
        base = store.read_run(db, record.base_run_id)
        if base is not None:
            return _chosen(db, base, config, seen | {record.run_id})
    closing = store.closing_snapshots(db, record.game_id)
    if record.cutoff_label is None:
        return _Snapshots([], store.latest_snapshots(db, record.game_id, record.cutoff_at), closing, [])
    slot = reference_slot(record, config)
    cutoff = store.slot_snapshots(db, record.game_id, record.cutoff_at) if slot != record.cutoff_at else []
    reference = store.slot_snapshots(db, record.game_id, slot)
    return _Snapshots(cutoff, reference, closing, [])


def price_run(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    config: PricerSettings,
    sims: Simulations,
    record: RunRecord,
    now: datetime,
    code_commit: str | None = None,
    only_posted: bool = False,
) -> Priced:
    """Price a run against its snapshots and write what it makes. A run that failed its own checks
    is skipped, as the design has it: its row is written and nothing else."""
    version = store.register_pricer(db, config, code_commit, now)
    record = _with_pricer(record, version)
    store.write_run(db, paths, record)
    priced = Priced(record.run_id)
    if not record.checks_passed:
        log.warning("Run %s failed its own checks, so it isn't priced.", record.run_id)
        return priced
    data = store.market_data(db)
    chosen = _chosen(db, record, config)
    read, found = read_snapshots(db, chosen.every, data, config)
    model = Model(sims)
    rows = projections(model, data.markets, config)
    lines = priced_lines(model, data.markets.values(), _posted(read.quotes), config, only_posted)
    checks = [*check_projections(model, rows), *check_shares(lines, data.markets), *check_market(read.quotes)]
    priced.failed = failed(checks)
    if priced.failed:
        for one in priced.failed:
            log.error(
                "Run %s fails the pricing check %s: %s", record.run_id, one.name, ", ".join(one.broken[:5])
            )
        return priced
    _keep_consensus(db, read, found, code_commit)
    store.write_projections(db, record.run_id, rows)
    store.write_market_projections(db, record.run_id, lines)
    priced.projections, priced.lines = len(rows), len(lines)
    for snapshot_id, edges in _edges(db, record, model, read, found, chosen, data, config).items():
        store.write_edges(db, record.run_id, [snapshot_id], edges, now, code_commit)
        priced.edges[snapshot_id] = Counter(edge.status for edge in edges)
    return priced


def _with_pricer(record: RunRecord, version: str) -> RunRecord:
    return replace(record, model_versions={**record.model_versions, "pricer": version})


def _keep_consensus(
    db: duckdb.DuckDBPyConnection, read: Read, found: Sequence[Snapshot], code_commit: str | None
) -> None:
    """Write the consensus of the snapshots not read yet, once their checks have passed."""
    held = store.already_read(db, [one.snapshot_id for one in found])
    missing = [one.snapshot_id for one in found if one.snapshot_id not in held]
    if missing:
        store.write_consensus(
            db, missing, [row for row in read.rows if row.snapshot_id in set(missing)], code_commit
        )


def reprice(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    config: PricerSettings,
    run_id: str,
    snapshot_ids: Sequence[int],
    now: datetime,
    code_commit: str | None = None,
    sims: Simulations | None = None,
) -> Priced:
    """Price a stored run against some snapshots, from the simulated games kept in its folder.

    Raises PricerError for a run with no row or no kept games."""
    record = store.read_run(db, run_id)
    if record is None:
        raise PricerError(f"There is no run {run_id} in output.projection_runs.")
    priced = Priced(run_id)
    if not record.checks_passed:
        return priced
    if sims is None:
        if record.sims_path is None:
            raise PricerError(f"Run {run_id} didn't keep its simulated games, so it can't be priced again.")
        sims = read_simulations(store.sims_folder(paths, record.sims_path))
    data = store.market_data(db)
    chosen = _chosen(db, record, config)
    chosen = _Snapshots(chosen.cutoff, chosen.reference, chosen.closing, list(snapshot_ids))
    asked = sorted(set(snapshot_ids))
    read, found = read_snapshots(db, asked, data, config)
    model = Model(sims)
    # A line posted now that the run hasn't priced is priced from the stored games.
    lines = priced_lines(model, data.markets.values(), _posted(read.quotes), config, only_posted=True)
    priced.failed = failed([*check_shares(lines, data.markets), *check_market(read.quotes)])
    if priced.failed:
        for one in priced.failed:
            log.error("Run %s fails the pricing check %s: %s", run_id, one.name, ", ".join(one.broken[:5]))
        return priced
    _keep_consensus(db, read, found, code_commit)
    store.write_market_projections(db, run_id, lines, replace=False)
    for snapshot_id, edges in _edges(db, record, model, read, found, chosen, data, config).items():
        store.write_edges(db, run_id, [snapshot_id], edges, now, code_commit)
        priced.edges[snapshot_id] = Counter(edge.status for edge in edges)
    return priced


@dataclass
class Updated:
    """What ``update`` did: the snapshots read into the consensus, what was left out of them, and
    each run priced again."""

    snapshots: int = 0
    report: DropReport = field(default_factory=DropReport)
    priced: list[Priced] = field(default_factory=list)


def update(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    config: PricerSettings,
    since: datetime,
    now: datetime,
    code_commit: str | None = None,
) -> Updated:
    """Read every snapshot taken since a time that hasn't been read yet, then price the newest live
    run of each of their games against the ones taken at or after its cutoff that gave a market. A
    snapshot is read once, whether or not it gave one."""
    data = store.market_data(db)
    new = store.without_consensus(db, since)
    updated = Updated(len(new), build_consensus(db, new, data, config, code_commit))
    priced_at = store.with_consensus(db, new)
    by_game: dict[str, list[Snapshot]] = defaultdict(list)
    for snapshot in store.snapshots(db, new):
        by_game[snapshot.game_id].append(snapshot)
    for game_id, run_id in db.execute(queries.NEWEST_RUNS, [sorted(by_game)]).fetchall():
        record = store.read_run(db, run_id)
        if record is None:
            continue
        done = store.priced_snapshots(db, run_id)
        # A snapshot that gave no market, as of first baskets alone, has nothing to price.
        asked = [
            one.snapshot_id
            for one in by_game[game_id]
            if one.snapshot_at >= record.cutoff_at
            and one.snapshot_id not in done
            and one.snapshot_id in priced_at
        ]
        if asked:
            updated.priced.append(reprice(db, paths, config, run_id, asked, now, code_commit))
    return updated
