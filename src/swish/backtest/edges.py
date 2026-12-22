"""Past seasons replayed at the three cutoffs: the simulator, at stage 2 or 3, and the pricer, with every
priced side scored as a bet against the close and against what happened.

The design is in the Backtest and scoring tab, under "Cutoff times" and "Scoring against the
market". What was chosen is in docs/decisions/2026-12-20-closing-line-value.md.

``walk_edges`` walks the dates as every backtest does. For each game and each of the morning,
afternoon and pre-tip runs asked for:

1. The game's context is built for the stage from what was known at the run's cutoff
   (``swish.common.runs.cutoff_of``, the instants the live runs are made at) and the game is played
   ``sims`` times, as ``swish backtest simulator`` plays it.
2. The pricer sets the simulated games beside the snapshots that decide the run's flags
   (``swish.pricer.price.price_reference``): for a morning or afternoon run the pull of each market
   set made 15 minutes after the cutoff, and for a pre-tip run the pull made for its cutoff. They
   are chosen and compared by the code a live run is priced by, so a flag here is a flag there.
3. Every side with a price on offer becomes a bet (``swish.backtest.bets``), taken at the best
   price at the line that book posted, and is scored against the game's close and its box score.

Only the snapshots that decide the flags are priced. A later snapshot of the same market is a bet
a person could also have made, but the same edge counted again every 15 minutes would count one
opinion many times.

The walk reads the close and the results of its games before it starts, as the season check does,
and hands them to nothing that projects: the context is built through the feature builder's
reader, which holds no market table and nothing after the cutoff.
"""

import time
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.bets import Around, Bet, Table, bet_of, joined, kin_of, scored, table_of
from swish.backtest.clv import read_closes, read_results
from swish.backtest.errors import BacktestError
from swish.backtest.simulator import hold_back
from swish.backtest.walk import RUNS, cutoff_of
from swish.common import PricerSettings, SimulatorSettings, SwishError
from swish.features import Registry, context_from
from swish.features.known import Known
from swish.pricer.compare import SCORING_ONLY
from swish.pricer.price import Reference, price_reference
from swish.pricer.settle import Market
from swish.pricer.store import market_data
from swish.simulator import RunSettings, simulate
from swish.simulator.league import count_rates
from swish.simulator.rates import LeagueRates
from swish.simulator.record import BACKTEST

__all__ = ["STAGES", "Replayed", "check_dates", "joined_replays", "walk_edges"]

# The stages a replay can be played at. Stage 1 has no props, so it has no bets worth a replay.
STAGES = (2, 3)


@dataclass
class Replayed:
    """What a replay of past cutoffs gives. ``played`` counts the runs made, by cutoff, ``priced``
    those of them with a snapshot that decides their flags, by cutoff and market set, and
    ``failed`` those that failed their own run checks and so weren't priced. ``sides`` counts every
    side the pricer set beside the market, and ``unpriced`` those of them no bettable book had a
    price for, by cutoff. ``unconfirmed`` counts the pre-tip runs priced with fewer than two
    teams' starters confirmed by the cutoff, whose flags the pricer holds back. ``skipped`` counts
    the games that couldn't be played, by the reason, with the first of each. ``table`` has the
    bets, and ``stage`` is the stage the games were played at."""

    runs: tuple[str, ...]
    sims: int
    stage: int = 2
    games: int = 0
    dates: int = 0
    seconds: float = 0.0
    played: Counter[str] = field(default_factory=Counter)
    priced: Counter[tuple[str, str]] = field(default_factory=Counter)
    failed: Counter[str] = field(default_factory=Counter)
    sides: Counter[str] = field(default_factory=Counter)
    unpriced: Counter[str] = field(default_factory=Counter)
    unconfirmed: Counter[str] = field(default_factory=Counter)
    skipped: Counter[str] = field(default_factory=Counter)
    first_skip: dict[str, str] = field(default_factory=dict)
    table: Table | None = None


def joined_replays(parts: Sequence[Replayed]) -> Replayed:
    """Replays of dates apart, as one: what each counted, added up, and their bets, laid end to
    end. The time is the longest's, as the walks ran side by side."""
    whole = Replayed(parts[0].runs, parts[0].sims, parts[0].stage)
    for part in parts:
        whole.games += part.games
        whole.dates += part.dates
        whole.seconds = max(whole.seconds, part.seconds)
        for name in ("played", "priced", "failed", "sides", "unpriced", "unconfirmed", "skipped"):
            getattr(whole, name).update(getattr(part, name))
        for reason, first in part.first_skip.items():
            whole.first_skip.setdefault(reason, first)
    tables = [part.table for part in parts if part.table is not None and len(part.table)]
    whole.table = (
        joined(tables) if tables else next((part.table for part in parts if part.table is not None), None)
    )
    return whole


def check_dates(db: duckdb.DuckDBPyConnection, first: date, last: date, holdout: bool) -> None:
    """Raises BacktestError if the dates reach into the season held back and ``holdout`` doesn't
    say to score it, before anything long is read for them."""
    hold_back(db.execute(queries.SIMULATED_GAMES, [first, last]).fetchall(), first, last, holdout)


def bets_of_run(
    game_date: date,
    game_id: str,
    run: str,
    reference: Reference,
    config: PricerSettings,
    replayed: Replayed | None = None,
) -> list[Bet]:
    """The bets of one run: every edge against the snapshots that decide its flags that has a price
    on offer. ``reference`` is what ``price_reference`` gave."""
    market_of = {
        (row.snapshot_id, row.market_key, row.player_id, row.outcome, row.line): row for row in reference.rows
    }
    bets: list[Bet] = []
    for edge in reference.edges:
        if edge.status == SCORING_ONLY:
            continue
        row = market_of.get((edge.snapshot_id, edge.market_key, edge.player_id, edge.outcome, edge.line))
        bet = bet_of(
            game_date,
            game_id,
            run,
            edge,
            config,
            is_thin=row is not None and row.is_thin,
            is_one_sided=row is not None and row.is_one_sided,
            starters_unconfirmed=reference.starters_unconfirmed,
        )
        if replayed is not None:
            replayed.sides[run] += 1
            replayed.unpriced[run] += bet is None
        if bet is not None:
            bets.append(bet)
    return bets


def walk_edges(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    runs: Sequence[str],
    registry: Registry,
    config: SimulatorSettings,
    pricer: PricerSettings,
    around: Around,
    *,
    stage: int = 2,
    sims: int = 2000,
    every: int = 1,
    holdout: bool = False,
    progress: Callable[[int, int], None] | None = None,
) -> Replayed:
    """Play every ``every``-th finished regular season game from ``first`` to ``last`` at ``stage``
    at each of ``runs``, price each run against the snapshots that decide its flags, and score
    every priced side as a bet. ``around`` is how results have fallen around closing lines
    (``swish.backtest.clv.read_around``), which a bet whose line has moved by the close is scored
    with. ``progress`` is told how many runs are done, of how many.

    Raises BacktestError for a run or a stage there isn't, if the dates reach into the holdout
    season without ``holdout``, or the season before a game's has no games to count the league's
    rates from.
    """
    if stage not in STAGES:
        raise BacktestError(f"A replay is played at stage 2 or 3, and {stage} was asked for.")
    unknown = [run for run in runs if run not in RUNS]
    if unknown or not runs:
        raise BacktestError(
            f"The runs are {', '.join(RUNS)}, and {', '.join(unknown) or 'none'} was asked for."
        )
    began = time.perf_counter()
    found = db.execute(queries.SIMULATED_GAMES, [first, last]).fetchall()
    hold_back(found, first, last, holdout)
    chosen = found[::every]
    replayed = Replayed(tuple(runs), sims, stage)
    data = market_data(db)
    markets: Mapping[str, Market] = data.markets
    kin = kin_of(markets)
    game_ids = [game_id for _, game_id, _, _ in chosen]
    closes = read_closes(db, game_ids) if chosen else {}
    results = read_results(db, game_ids) if chosen else {}
    by_date: defaultdict[date, defaultdict[tuple[datetime, str], list[tuple[str, int]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for game_date, game_id, tip_at, season in chosen:
        for run in runs:
            by_date[game_date][cutoff_of(run, game_date, tip_at), run].append((game_id, int(season)))
    leagues: dict[int, LeagueRates] = {}
    fits: dict[Hashable, Any] = {}
    bets: list[Bet] = []
    done, of = 0, len(chosen) * len(runs)
    replayed.games = len(chosen)
    for game_date in sorted(by_date):
        replayed.dates += 1
        for (cutoff, run), games in sorted(by_date[game_date].items()):
            made_here = []
            with Known(db, cutoff, fits) as known:
                for game_id, season in games:
                    if season - 1 not in leagues:
                        try:
                            leagues[season - 1] = count_rates(db, season - 1)
                        except SwishError as error:
                            raise BacktestError(
                                f"Stage {stage} reads the league's rates of the season before a game's. "
                                f"{error}"
                            ) from None
                    try:
                        context = context_from(known, registry, game_id, stage=stage)
                        made = simulate(
                            context,
                            RunSettings(stage=stage, sims=sims, run_type=BACKTEST, cutoff_label=run),
                            config,
                            league=leagues[season - 1],
                        )
                    except SwishError as error:
                        reason = type(error).__name__
                        replayed.skipped[reason] += 1
                        replayed.first_skip.setdefault(reason, f"{game_id} at the {run} run: {error}")
                        done += 1
                        continue
                    made_here.append((game_id, made))
            # The market is read once the reader is closed: nothing that projects is open beside it.
            for game_id, made in made_here:
                done += 1
                replayed.played[run] += 1
                if not made.record.checks_passed:
                    # The pricer skips a run that failed its own checks, as the design has it.
                    replayed.failed[run] += 1
                    continue
                reference = price_reference(db, pricer, made.simulations, made.record, data)
                replayed.unconfirmed[run] += bool(reference.snapshot_ids) and reference.starters_unconfirmed
                for market_set in {"props" if markets[row.market_key].is_player else "game_lines"
                                   for row in reference.rows if row.market_key in markets}:  # fmt: skip
                    replayed.priced[run, market_set] += 1
                for bet in bets_of_run(game_date, game_id, run, reference, pricer, replayed):
                    bets.append(
                        scored(
                            bet, closes.get(game_id, {}), results.get(game_id), markets, kin, around, pricer
                        )
                    )
                if progress is not None:
                    progress(done, of)
    replayed.table = table_of(bets, markets, data.books)
    replayed.seconds = time.perf_counter() - began
    return replayed
