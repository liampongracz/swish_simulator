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
  percent held it. For that each result is placed among the simulated games kept in the run's folder,
  as ``swish backtest simulator`` does it, so that a calibrated run reads 50 and 80 whatever the
  statistic (``_pit_inside``). A run whose folder is gone is counted from its stored percentiles, which
  reads low for a statistic with few values (``_inside``).
- **With and without the overrides.** A scored run with an override in it has a shadow run, the same
  run made without it. The two are scored side by side (``swish.backtest.pairs``).

Each day's bets are kept as a Parquet file under the backtests folder and its scores as a row of
output.backtest_runs with its rows of output.backtest_scores. ``score_to_date`` then scores every
live day so far as one, under the ID ``live``: its flagged bets and their closing line value are
the third part of the edge confirmation test. A bet's status is the one stored when it was priced,
so the bets of the days before the flag rule there is now (``live_test_from`` in
``config/pricer.toml``) are left out of it.

**The database is visited twice for each of them, briefly.** The morning chain runs beside the
lanes that pull odds and price them, and they wait for the database while it is held. So a day's
rows are read in one visit, everything that takes time is done with the database closed (the bets
scored, the files written and read, the dates resampled for every segment), and a second visit
writes the scores.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from swish.backtest import pairs, queries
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
from swish.backtest.pairs import GAME_STATS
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
from swish.db import visit
from swish.pricer import store
from swish.pricer.compare import Edge
from swish.pricer.consensus import ConsensusRow
from swish.pricer.model import Model
from swish.pricer.price import build_consensus, reference_snapshots, starters_unconfirmed
from swish.pricer.stats import PLAYER_STATS, counted
from swish.pricer.store import MarketData
from swish.simulator.errors import SimulatorError
from swish.simulator.files import read_simulations
from swish.simulator.output import Simulations

__all__ = ["HYPOTHESIS", "LIVE_ID", "LiveDay", "projection_scores", "score_day", "score_to_date"]

# The backtest every live day so far is scored under.
LIVE_ID = "live"
HYPOTHESIS = "Flagged bets have positive closing line value."


@dataclass
class LiveDay:
    """What scoring one day's live runs found. ``runs`` counts the runs scored by cutoff,
    ``missing`` the games with no run at a cutoff, ``unpriced`` the runs with no edge against the
    snapshots that decide their flags, and ``stale`` the runs whose inputs were out of date.
    ``unsettled`` counts the games with no final score yet, and ``unkept`` the runs whose simulated
    games are gone, so that their ranges are read from the percentiles. ``table`` has the day's bets,
    ``projections`` the rows of its projections set against what happened, and ``file`` where the
    bets were written, if there were any. ``pairs`` counts the runs with an override that have a
    shadow run beside them, ``shadow`` has the shadow runs' bets, and ``overridden`` what both runs
    of each pair projected set against what happened."""

    day: date
    games: int = 0
    runs: Counter[str] = field(default_factory=Counter)
    missing: Counter[str] = field(default_factory=Counter)
    unpriced: Counter[str] = field(default_factory=Counter)
    stale: int = 0
    unsettled: int = 0
    unkept: int = 0
    table: Table | None = None
    projections: dict[str, np.ndarray] = field(default_factory=dict)
    file: Path | None = None
    pairs: int = 0
    shadow: Table | None = None
    overridden: dict[str, np.ndarray] = field(default_factory=dict)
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
    """Whether a result fell inside a range between two stored percentiles: 1 inside it, 0 outside, a
    half on either end, and no answer (NaN) for a range with no width.

    This is for a run whose simulated games are gone. How much of the chance sits on a range's end
    isn't known from the percentiles, and a half is right on average only for a count with many
    values. Where a player has no assist in a third of his games, the 10th percentile is 0 and there is
    nothing below it: his games without one should count as more than half in, and a calibrated 80
    percent reads low. Where 9 games in 10 have no block, all four percentiles are 0 and a half would
    score a calibrated 90 percent as 45, so such a range isn't counted at all."""
    if low is None or high is None or low == high:
        return np.nan
    if low < actual < high:
        return 1.0
    return 0.5 if actual in (low, high) else 0.0


def _pit_inside(simulated: np.ndarray, actual: float, low_q: float, high_q: float) -> float:
    """How much of a result's place among its simulated numbers is between two quantiles, from 0 to 1.

    A result the simulated games also had has no one place among them but a stretch, as wide as the
    share of them equal to it. ``swish.backtest.scoring.placed`` draws a point of the stretch at random.
    This is the chance that the point is between the two, so it draws nothing and a day scored again
    says the same. For a calibrated run it averages ``high_q - low_q`` whatever the statistic."""
    below, level = float((simulated < actual).mean()), float((simulated == actual).mean())
    if not level:
        return 1.0 if low_q <= below < high_q else 0.0
    return max(0.0, min(below + level, high_q) - max(below, low_q)) / level


class _Simulated:
    """A run's simulated numbers of each player, over the games he took the floor in, and of the game,
    as its stored projections were summed up from them."""

    def __init__(self, sims: Simulations) -> None:
        self._model = Model(sims)
        self._stats = {name: counted(sims, name) for name in PLAYER_STATS}

    def game(self, stat: str) -> np.ndarray:
        sims = self._model.sims
        return sims.margin if stat == "margin" else sims.total

    def player(self, player_id: int, stat: str) -> np.ndarray:
        found, at = self._stats[stat], self._model.places.get(player_id)
        if found is None or at is None:
            return np.empty(0)
        kept = self._model.played[:, *at] & found.known[:, *at]
        numbers: np.ndarray = found.values[:, *at][kept]
        return numbers


def _simulated(paths: Paths, sims_path: str | None) -> _Simulated | None:
    """The simulated games kept in a run's folder, or None where they are gone."""
    if sims_path is None:
        return None
    try:
        return _Simulated(read_simulations(store.sims_folder(paths, sims_path)))
    except SimulatorError:
        return None


def _projection_rows(
    day: date,
    game_id: str,
    cutoff: str,
    players: Sequence[tuple],
    game: Sequence[tuple],
    results: Results,
    simulated: _Simulated | None,
) -> list[tuple]:
    """One run's projections set against what happened: for each player who played and each
    statistic the box score has, and for the game's margin and total, the projected mean, the
    result, and how far the result fell inside the middle 50 and the middle 80 percent. ``players`` and
    ``game`` are the run's stored rows. The ranges are of its ``simulated`` games, and of the stored
    percentiles without them."""

    def row(entity: str, stat: str, projected: tuple, actual: float, numbers: np.ndarray | None) -> tuple:
        mean, p10, p25, p75, p90 = projected
        if numbers is None or not len(numbers):
            half, most = _inside(actual, p25, p75), _inside(actual, p10, p90)
        else:
            half, most = _pit_inside(numbers, actual, 0.25, 0.75), _pit_inside(numbers, actual, 0.1, 0.9)
        return (day, game_id, cutoff, entity, stat, float(mean), float(actual), half, most)

    rows: list[tuple] = []
    for entity, stat, *projected in players:
        if stat not in PLAYER_STATS or not str(entity).lstrip("-").isdigit():
            continue
        actual = results.players.get(int(entity), {}).get(stat)
        if actual is None or projected[0] is None:
            continue
        numbers = None if simulated is None else simulated.player(int(entity), stat)
        rows.append(row(str(entity), stat, tuple(projected), actual, numbers))
    real = {"margin": results.margin, "total": results.total}
    for stat, *projected in game:
        if stat in GAME_STATS and projected[0] is not None:
            numbers = None if simulated is None else simulated.game(stat)
            rows.append(row("game", stat, tuple(projected), real[stat], numbers))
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


@dataclass(frozen=True)
class _Run:
    """One live run as a day's scoring reads it: its stored edges against the snapshots that decide
    its flags, each with whether its market was thin and one-sided, its stored projections, where its
    simulated games are kept, and the shadow run beside it, if it has one."""

    game_id: str
    label: str
    run_id: str
    stage: int
    n_sims: int
    feature_set_id: str
    stale: bool
    starters_unconfirmed: bool
    edges: list[tuple]
    players: list[tuple]
    game: list[tuple]
    sims_path: str | None
    pair: pairs.Pair | None


@dataclass
class _Read:
    """What a day's scoring reads from the database, in its one visit."""

    data: MarketData
    game_ids: list[str]
    closes: dict[str, dict[tuple[str, int | None], list[ConsensusRow]]]
    results: dict[str, Results]
    runs: list[_Run]
    missing: Counter[str]


def _read_day(
    db: duckdb.DuckDBPyConnection, day: date, config: PricerSettings, code_commit: str | None
) -> _Read | None:
    """Everything a day's scoring needs from the database, or None for a day with no live run."""
    game_ids = [str(game_id) for game_id, _ in db.execute(queries.LIVE_GAMES, [day]).fetchall()]
    if not game_ids:
        return None
    data = store.market_data(db)
    _read_closes_first(db, game_ids, data, config, code_commit)
    read = _Read(data, game_ids, read_closes(db, game_ids), read_results(db, game_ids), [], Counter())
    newest: defaultdict[str, dict[str, str]] = defaultdict(dict)
    for game_id, run_id, label in db.execute(queries.LIVE_SCORED_RUNS, [game_ids]).fetchall():
        # The newest of a label, where an earlier one is also the game's newest run of any kind.
        newest[game_id][label] = run_id
    for game_id in game_ids:
        for label in RUNS:
            run_id = newest[game_id].get(label)
            run = None if run_id is None else store.read_run(db, run_id)
            if run_id is None or run is None:
                read.missing[label] += 1
                continue
            stale = run.stale_inputs is not None
            scored_too = game_id in read.results and not stale
            decide = reference_snapshots(db, run, config)
            read.runs.append(
                _Run(
                    game_id=game_id,
                    label=label,
                    run_id=run_id,
                    stage=run.stage_number,
                    n_sims=run.n_sims,
                    feature_set_id=run.feature_set_id,
                    stale=stale,
                    starters_unconfirmed=starters_unconfirmed(db, run),
                    edges=db.execute(queries.STORED_EDGES, [run_id, decide]).fetchall(),
                    players=db.execute(queries.PLAYER_PROJECTIONS, [run_id]).fetchall() if scored_too else [],
                    game=db.execute(queries.GAME_PROJECTIONS, [run_id]).fetchall() if scored_too else [],
                    sims_path=run.sims_path,
                    pair=None if stale else pairs.read_pair(db, run_id, decide, projections=scored_too),
                )
            )
    return read


def _folder(paths: Paths) -> Path:
    return paths.writable(paths.backtests / "live")


def _projections_file(folder: Path, day: date) -> Path:
    return folder / f"{day.isoformat()}.projections.parquet"


def _bets_file(folder: Path, day: date) -> Path:
    return folder / f"{day.isoformat()}.bets.parquet"


def _shadow_bets_file(folder: Path, day: date) -> Path:
    return folder / f"{day.isoformat()}.shadow_bets.parquet"


def _overrides_file(folder: Path, day: date) -> Path:
    return folder / f"{day.isoformat()}.overrides.parquet"


def _keep(file: Path, rows: Sequence[object], write: Callable[[Path], None]) -> None:
    """Write a day's file of one kind, or delete it if the day has no row of it: a day scored again
    with nothing of a kind left loses that kind's file, so that every day so far, read from these
    files, never counts what the day no longer has."""
    if rows:
        write(file)
    else:
        file.unlink(missing_ok=True)


def score_day(
    paths: Paths,
    day: date,
    config: PricerSettings,
    around: Around,
    now: datetime,
    code_commit: str | None = None,
) -> LiveDay:
    """Score the live runs of one day's games against the close and against what happened, keep
    the day's bets as a file, and write the day's row and scores. A day scored before is scored
    again in its place, so a box score or a close that arrived late is picked up.

    The database is visited to read the day's rows and again to write its scores, and is closed
    while the bets are scored, the files written and the dates resampled."""
    scored_day = LiveDay(day)
    with visit(paths) as db:
        read = _read_day(db, day, config, code_commit)
    if read is None:
        return scored_day
    data = read.data
    kin = kin_of(data.markets)
    scored_day.games = len(read.game_ids)
    scored_day.unsettled = sum(game_id not in read.results for game_id in read.game_ids)
    scored_day.missing = read.missing

    def bets_of(run: _Run, edges: Sequence[tuple]) -> list[Bet]:
        made: list[Bet] = []
        for *edge, is_thin, is_one_sided in edges:
            bet = bet_of(
                day, run.game_id, run.label, _edge(edge), config.at_stage(run.stage),
                is_thin=bool(is_thin), is_one_sided=bool(is_one_sided),
                starters_unconfirmed=run.starters_unconfirmed, stale=run.stale,
            )  # fmt: skip
            if bet is not None:
                close, results = read.closes.get(run.game_id, {}), read.results.get(run.game_id)
                made.append(scored(bet, close, results, data.markets, kin, around, config))
        return made

    bets: list[Bet] = []
    without: list[Bet] = []
    projected: list[tuple] = []
    overridden: list[tuple] = []
    for run in read.runs:
        scored_day.runs[run.label] += 1
        scored_day.stale += run.stale
        results = read.results.get(run.game_id)
        mine = bets_of(run, run.edges)
        bets.extend(mine)
        scored_day.unpriced[run.label] += not mine
        if results is not None and not run.stale:
            simulated = _simulated(paths, run.sims_path)
            scored_day.unkept += simulated is None
            projected.extend(
                _projection_rows(day, run.game_id, run.label, run.players, run.game, results, simulated)
            )
        if run.pair is not None:
            scored_day.pairs += 1
            without.extend(bets_of(run, run.pair.edges))
            if results is not None:
                overridden.extend(pairs.pair_rows(day, run.game_id, run.label, run.pair, results))
    scored_day.table = table_of(bets, data.markets, data.books)
    scored_day.projections = _projection_columns(projected)
    scored_day.shadow = table_of(without, data.markets, data.books)
    scored_day.overridden = pairs.pair_columns(overridden)
    folder = _folder(paths)
    folder.mkdir(parents=True, exist_ok=True)
    table, shadow = scored_day.table, scored_day.shadow
    _keep(_bets_file(folder, day), bets, lambda file: write_bets(table, file))
    _keep(_shadow_bets_file(folder, day), without, lambda file: write_bets(shadow, file))
    _keep(_projections_file(folder, day), projected, lambda file: write_rows(scored_day.projections, file))
    _keep(_overrides_file(folder, day), overridden, lambda file: write_rows(scored_day.overridden, file))
    scored_day.file = _bets_file(folder, day) if bets else None
    scored_day.scores = [
        *scores_of(table),
        *projection_scores(scored_day.projections),
        *pairs.bet_scores(table, shadow),
        *pairs.projection_scores(scored_day.overridden),
        *pairs.override_scores(scored_day.overridden),
    ]
    sims = {run.n_sims for run in read.runs}
    feature_sets = {run.feature_set_id for run in read.runs}
    row = BacktestRun(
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
            "pairs": scored_day.pairs,
        },
        hypothesis=HYPOTHESIS,
        feature_set_id=next(iter(feature_sets)) if len(feature_sets) == 1 else None,
        n_sims=next(iter(sims)) if len(sims) == 1 else None,
        scores_path=None if scored_day.file is None else relative(paths, scored_day.file),
        code_commit=code_commit,
    )
    with visit(paths) as db:
        record(db, row, scored_day.scores)
    return scored_day


def _together(days: Sequence[Mapping[str, np.ndarray]]) -> dict[str, np.ndarray]:
    """The same columns of several days, laid end to end."""
    return {name: np.concatenate([one[name] for one in days]) for name in days[0]}


def score_to_date(
    paths: Paths, now: datetime, code_commit: str | None = None, bets_from: date | None = None
) -> tuple[Table | None, list[Score]]:
    """Score every live day so far as one, from each day's kept files, and write it under the ID
    ``live``. Gives the bets, or None where no day has any, and the scores.

    The days are the ones with a row of their own, whether or not they had a bet: a day with
    projections and no odds still counts toward the projections' scores. With ``bets_from``
    (``live_test_from`` in ``config/pricer.toml``) the bets of the days before it are left out:
    they were flagged by an earlier rule, and these bets are the third part of the test of the
    rule there is now. Their projections count all the same. The database is visited to
    read which days there are and again to write the scores. The files are read, joined and scored
    with it closed: by the middle of a season they are a hundred days of bets."""
    with visit(paths) as db:
        data = store.market_data(db)
        days = [day for (day,) in db.execute(queries.LIVE_DAYS_SCORED, [LIVE_ID]).fetchall()]
    folder = _folder(paths)
    tables: list[Table] = []
    shadows: list[Table] = []
    projections: list[dict[str, np.ndarray]] = []
    overridden: list[dict[str, np.ndarray]] = []
    for day in days:
        if bets_from is None or day >= bets_from:
            for file, bets in ((_bets_file(folder, day), tables), (_shadow_bets_file(folder, day), shadows)):
                if file.is_file():
                    bets.append(read_bets(file, data.markets, list(data.books)))
        for file, rows in (
            (_projections_file(folder, day), projections),
            (_overrides_file(folder, day), overridden),
        ):
            if file.is_file():
                rows.append(read_rows(file))
    if not tables and not projections:
        return None, []
    table = joined(tables) if tables else None
    scores = scores_of(table) if table is not None else []
    if projections:
        scores += projection_scores(_together(projections))
    scores += pairs.bet_scores(table, joined(shadows) if shadows else None)
    if overridden:
        together = _together(overridden)
        scores += pairs.projection_scores(together) + pairs.override_scores(together)
    row = BacktestRun(
        backtest_run_id=LIVE_ID,
        description="Every live day scored so far, as one: the third part of the edge confirmation test.",
        start_date=min(days),
        end_date=max(days),
        split=LIVE,
        created_at=now,
        cutoff_rule=", ".join(RUNS),
        hypothesis=HYPOTHESIS,
        code_commit=code_commit,
    )
    with visit(paths) as db:
        record(db, row, scores)
    return table, scores
