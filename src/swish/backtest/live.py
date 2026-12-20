"""The live runs scored the next morning, by the rules the backtest scores past seasons by.

The design is in the Backtest and scoring tab, under "Live tracking": "every live run is scored the
next morning by the same rules. Live results are the only fully honest test of information timing."
What was chosen is in docs/decisions/2026-12-20-closing-line-value.md.

``score_day`` scores one day's games:

- **Which runs.** The newest live run of each game at each of the morning, afternoon and pre-tip
  cutoffs that passed its checks (``api.latest_runs``). A game with no run at a cutoff, because it
  was missed or the queue wasn't on yet, is counted and scored at the cutoffs it has.
- **Which prices.** Each run's stored edges against the snapshots that decide its flags
  (``swish.pricer.price.reference_snapshots``), which are the prices a bet on them would have been
  made at. A run is priced again every 15 minutes until the tip, and those later rows are the same
  opinion against a later market, so they aren't bets of their own.
- **The close.** Each bet is set against the game's closing snapshots as the pricer read them into
  market.consensus, at the line the bet was taken at (``swish.backtest.bets.closing_price``). The
  morning and afternoon runs need no pricing against the close for this: the close is read here.
  A closing snapshot the pricer hasn't read yet, such as one bought back this morning, is read
  first.
- **Stale runs.** A run whose inputs were out of date when it started is scored under ``stale``
  and in nothing else.
- **The projections.** Each run's stored projection of every player who played, and of the game's
  margin and total, against what happened: the mean's miss and how often the middle 50 and 80
  percent held it.

Each day's bets are kept as a Parquet file under the backtests folder and its scores as a row of
output.backtest_runs with its rows of output.backtest_scores. ``score_to_date`` then scores every
live day so far as one, under the ID ``live``: its flagged bets and their closing line value are
the third part of the edge confirmation test.
"""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.bets import (
    Around,
    Bet,
    Results,
    Score,
    Table,
    bet_of,
    joined,
    kin_of,
    scored,
    scores_of,
    table_of,
)
from swish.backtest.clv import read_closes, read_results
from swish.backtest.record import (
    LIVE,
    BacktestRun,
    read_bets,
    read_rows,
    record,
    relative,
    write_bets,
    write_rows,
)
from swish.backtest.walk import RUNS
from swish.common import Paths, PricerSettings
from swish.pricer import store
from swish.pricer.compare import Edge
from swish.pricer.price import build_consensus, reference_snapshots, starters_unconfirmed
from swish.pricer.stats import PLAYER_STATS
from swish.pricer.store import MarketData

__all__ = ["HYPOTHESIS", "LIVE_ID", "LiveDay", "projection_scores", "score_day", "score_to_date"]

# The backtest every live day so far is scored under.
LIVE_ID = "live"
HYPOTHESIS = "Flagged bets have positive closing line value."
# The statistics of a game its projection is scored on, by their names in output.projections.
GAME_STATS = ("margin", "total")


@dataclass
class LiveDay:
    """What scoring one day's live runs found. ``runs`` counts the runs scored by cutoff,
    ``missing`` the games with no run at a cutoff, ``unpriced`` the runs with no edge against the
    snapshots that decide their flags, and ``stale`` the runs whose inputs were out of date.
    ``unsettled`` counts the games with no final score yet. ``table`` has the day's bets,
    ``projections`` the rows of its projections set against what happened, and ``file`` where the
    bets were written, if there were any."""

    day: date
    games: int = 0
    runs: Counter[str] = field(default_factory=Counter)
    missing: Counter[str] = field(default_factory=Counter)
    unpriced: Counter[str] = field(default_factory=Counter)
    stale: int = 0
    unsettled: int = 0
    table: Table | None = None
    projections: dict[str, np.ndarray] = field(default_factory=dict)
    file: Path | None = None
    scores: list[Score] = field(default_factory=list)


def _edge(row: Sequence) -> Edge:
    (
        snapshot_id, market_key, player_id, outcome, line, model_prob, market_prob, edge, blend_prob,
        book_key, best_line, price, best_model_prob, prob_se, ev, is_off_market, status,
    ) = row  # fmt: skip
    return Edge(
        snapshot_id=int(snapshot_id),
        market_key=market_key,
        player_id=None if player_id is None else int(player_id),
        outcome=outcome,
        line=None if line is None else float(line),
        model_prob=float(model_prob),
        market_prob=float(market_prob),
        edge=float(edge),
        blend_prob=None if blend_prob is None else float(blend_prob),
        best_book_key=book_key,
        best_line=None if best_line is None else float(best_line),
        best_price_decimal=None if price is None else float(price),
        best_model_prob=None if best_model_prob is None else float(best_model_prob),
        prob_se=None if prob_se is None else float(prob_se),
        ev=None if ev is None else float(ev),
        is_off_market=bool(is_off_market),
        status=status,
    )


def _inside(actual: float, low: float | None, high: float | None) -> float:
    """Whether a result fell inside a range: 1 inside it, 0 outside, and a half on either end. A
    count is a whole number and so are most of a range's ends, and a calibrated range holds its
    share only if a result on an end is counted as half in."""
    if low is None or high is None:
        return np.nan
    if low < actual < high:
        return 1.0
    return 0.5 if actual in (low, high) else 0.0


def _projection_rows(
    db: duckdb.DuckDBPyConnection, day: date, game_id: str, run_id: str, cutoff: str, results: Results
) -> list[tuple]:
    """One run's projections set against what happened: for each player who played and each
    statistic the box score has, and for the game's margin and total, the projected mean, the
    result, and whether the result fell inside the middle 50 and the middle 80 percent."""
    rows: list[tuple] = []
    for entity, stat, mean, p10, p25, p75, p90 in db.execute(queries.PLAYER_PROJECTIONS, [run_id]).fetchall():
        if stat not in PLAYER_STATS or not str(entity).lstrip("-").isdigit():
            continue
        actual = results.players.get(int(entity), {}).get(stat)
        if actual is None or mean is None:
            continue
        rows.append(
            (day, game_id, cutoff, str(entity), stat, float(mean), float(actual),
             _inside(actual, p25, p75), _inside(actual, p10, p90))
        )  # fmt: skip
    real = {"margin": results.margin, "total": results.total}
    for stat, mean, p10, p25, p75, p90 in db.execute(queries.GAME_PROJECTIONS, [run_id]).fetchall():
        if stat in GAME_STATS and mean is not None:
            rows.append(
                (day, game_id, cutoff, "game", stat, float(mean), real[stat],
                 _inside(real[stat], p25, p75), _inside(real[stat], p10, p90))
            )  # fmt: skip
    return rows


_PROJECTION_COLUMNS: tuple[tuple[str, Any], ...] = (
    ("game_date", "datetime64[D]"), ("game_id", object), ("cutoff", object), ("entity", object),
    ("stat", object), ("projected", float), ("actual", float), ("inside_50", float), ("inside_80", float),
)  # fmt: skip


def _projection_columns(rows: Sequence[tuple]) -> dict[str, np.ndarray]:
    return {
        name: np.array([row[at] for row in rows], dtype=kind)
        for at, (name, kind) in enumerate(_PROJECTION_COLUMNS)
    }


def projection_scores(rows: Mapping[str, np.ndarray]) -> list[Score]:
    """The projections' scores, by cutoff and statistic: the mean's absolute miss (``mae``), its
    signed miss (``bias``, above zero where the projections ran high), and how often the middle 50
    and 80 percent held what happened (``coverage_50`` and ``coverage_80``)."""
    if not rows or not len(rows["projected"]):
        return []
    found: list[Score] = []
    apart = rows["projected"] - rows["actual"]
    for cutoff in RUNS:
        at_cutoff = rows["cutoff"] == cutoff
        for stat in (*PLAYER_STATS, *GAME_STATS):
            mine = at_cutoff & (rows["stat"] == stat)
            count = int(mine.sum())
            if not count:
                continue
            segment = f"cutoff={cutoff}|stat={stat}"
            found.append(Score(segment, "mae", float(np.abs(apart[mine]).mean()), count))
            found.append(Score(segment, "bias", float(apart[mine].mean()), count))
            for name in ("inside_50", "inside_80"):
                held = rows[name][mine]
                held = held[~np.isnan(held)]
                if len(held):
                    found.append(
                        Score(segment, name.replace("inside", "coverage"), float(held.mean()), len(held))
                    )
    return found


def _read_closes_first(
    db: duckdb.DuckDBPyConnection,
    game_ids: Sequence[str],
    data: MarketData,
    config: PricerSettings,
    code_commit: str | None,
) -> None:
    """Read into market.consensus the closing snapshots of some games that the pricer hasn't read
    yet: one bought back this morning is loaded by the parse step and may not have been priced."""
    closing = [int(one) for (one,) in db.execute(queries.CLOSING_SNAPSHOT_IDS, [list(game_ids)]).fetchall()]
    held = store.already_read(db, closing)
    unread = [snapshot_id for snapshot_id in closing if snapshot_id not in held]
    if unread:
        build_consensus(db, unread, data, config, code_commit)


def score_day(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    day: date,
    config: PricerSettings,
    around: Around,
    now: datetime,
    code_commit: str | None = None,
) -> LiveDay:
    """Score the live runs of one day's games against the close and against what happened, keep
    the day's bets as a file, and write the day's row and scores. A day scored before is scored
    again in its place, so a box score or a close that arrived late is picked up."""
    scored_day = LiveDay(day)
    game_ids = [game_id for game_id, _ in db.execute(queries.LIVE_GAMES, [day]).fetchall()]
    scored_day.games = len(game_ids)
    if not game_ids:
        return scored_day
    data = store.market_data(db)
    kin = kin_of(data.markets)
    _read_closes_first(db, game_ids, data, config, code_commit)
    closes, results = read_closes(db, game_ids), read_results(db, game_ids)
    scored_day.unsettled = sum(game_id not in results for game_id in game_ids)
    runs: defaultdict[str, dict[str, str]] = defaultdict(dict)
    for game_id, run_id, label in db.execute(queries.LIVE_SCORED_RUNS, [game_ids]).fetchall():
        # The newest of a label, where an earlier one is also the game's newest run of any kind.
        runs[game_id][label] = run_id
    bets: list[Bet] = []
    projected: list[tuple] = []
    sims: set[int] = set()
    feature_sets: set[str] = set()
    for game_id in game_ids:
        for label in RUNS:
            run_id = runs[game_id].get(label)
            run = None if run_id is None else store.read_run(db, run_id)
            if run_id is None or run is None:
                scored_day.missing[label] += 1
                continue
            scored_day.runs[label] += 1
            sims.add(run.n_sims)
            feature_sets.add(run.feature_set_id)
            stale = run.stale_inputs is not None
            scored_day.stale += stale
            snapshot_ids = reference_snapshots(db, run, config)
            unconfirmed = starters_unconfirmed(db, run)
            before = len(bets)
            for *edge, is_thin, is_one_sided in db.execute(
                queries.STORED_EDGES, [run_id, snapshot_ids]
            ).fetchall():
                bet = bet_of(
                    day, game_id, label, _edge(edge), config,
                    is_thin=bool(is_thin), is_one_sided=bool(is_one_sided),
                    starters_unconfirmed=unconfirmed, stale=stale,
                )  # fmt: skip
                if bet is not None:
                    bets.append(
                        scored(
                            bet,
                            closes.get(game_id, {}),
                            results.get(game_id),
                            data.markets,
                            kin,
                            around,
                            config,
                        )
                    )
            scored_day.unpriced[label] += len(bets) == before
            if game_id in results and not stale:
                projected.extend(_projection_rows(db, day, game_id, run_id, label, results[game_id]))
    scored_day.table = table_of(bets, data.markets, data.books)
    scored_day.projections = _projection_columns(projected)
    folder = paths.writable(paths.backtests / "live")
    folder.mkdir(parents=True, exist_ok=True)
    if bets:
        scored_day.file = folder / f"{day.isoformat()}.bets.parquet"
        write_bets(scored_day.table, scored_day.file)
    if projected:
        write_rows(scored_day.projections, folder / f"{day.isoformat()}.projections.parquet")
    scored_day.scores = [*scores_of(scored_day.table), *projection_scores(scored_day.projections)]
    record(
        db,
        BacktestRun(
            backtest_run_id=f"{LIVE_ID}_{day.isoformat()}",
            description=f"The live runs of {day.isoformat()} scored against the close and what happened.",
            start_date=day,
            end_date=day,
            split=LIVE,
            created_at=now,
            cutoff_rule=", ".join(label for label in RUNS if scored_day.runs[label]),
            layers={
                "runs": dict(scored_day.runs),
                "missing": dict(scored_day.missing),
                "stale": scored_day.stale,
            },
            hypothesis=HYPOTHESIS,
            feature_set_id=next(iter(feature_sets)) if len(feature_sets) == 1 else None,
            n_sims=next(iter(sims)) if len(sims) == 1 else None,
            scores_path=None if scored_day.file is None else relative(paths, scored_day.file),
            code_commit=code_commit,
        ),
        scored_day.scores,
    )
    return scored_day


def score_to_date(
    db: duckdb.DuckDBPyConnection, paths: Paths, now: datetime, code_commit: str | None = None
) -> tuple[Table | None, list[Score]]:
    """Score every live day so far as one, from each day's kept file, and write it under the ID
    ``live``. Gives the bets and the scores, or no bets where no day has any."""
    data = store.market_data(db)
    days = db.execute(queries.LIVE_DAYS_SCORED).fetchall()
    tables: list[Table] = []
    projections: list[dict[str, np.ndarray]] = []
    for day, scores_path in days:
        file = store.sims_folder(paths, scores_path)
        if file.is_file():
            tables.append(read_bets(file, data.markets, list(data.books)))
        beside = file.with_name(f"{day.isoformat()}.projections.parquet")
        if beside.is_file():
            projections.append(read_rows(beside))
    if not tables:
        return None, []
    table = joined(tables)
    scores = scores_of(table)
    if projections:
        scores += projection_scores(
            {name: np.concatenate([one[name] for one in projections]) for name in projections[0]}
        )
    record(
        db,
        BacktestRun(
            backtest_run_id=LIVE_ID,
            description="Every live day scored so far, as one: the third part of the edge confirmation test.",
            start_date=min(day for day, _ in days),
            end_date=max(day for day, _ in days),
            split=LIVE,
            created_at=now,
            cutoff_rule=", ".join(RUNS),
            hypothesis=HYPOTHESIS,
            code_commit=code_commit,
        ),
        scores,
    )
    return table, scores
