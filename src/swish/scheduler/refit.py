"""The Monday refit: the week's fits checked, and made the ones in use.

The design is in the Scheduler tab, under "The jobs", step 2 of the Monday chain. What was chosen
is in docs/decisions/2026-12-19-the-run-queue.md.

A fitted feature is as of the latest Monday whenever it is made (``swish.features.kept``), so the
first morning update of a week is what fits. There is nothing left for this step to fit. What it
does is check what was fitted before the week's runs are trusted with it:

1. It builds the features of the next game on the schedule, as a live run would. A fit the morning
   update didn't keep is worked out and kept here.
2. It reads every fit kept for the week back from its file.
3. It counts the league's rates again, which is how last week's corrections reach them.
4. It simulates that game a few hundred times and runs the run checks.

If all of that holds, the week's fits get a row in model.model_versions and become the active
version, and the version before is retired. The react lane then asks for a run of every game still
to tip. If any of it fails, nothing is made active, the command fails, and each run made until it
passes says in its record that it used fits that weren't checked.

The fits of a week replace the last week's on disk, so a failed check can't put last week's back. A
run still reads the new ones: the record and the alert are what say so.
"""

import json
import pickle
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import duckdb

from swish.common import Paths, Runtime, SwishError
from swish.db import DatabaseError, read_copy, read_snapshot, transaction, visit
from swish.features import (
    Context,
    live_context,
    read_registry,
    record_feature_set,
    refit_day,
    week_folder,
)
from swish.scheduler import queries
from swish.simulator import LeagueRates, Run, RunSettings, simulate
from swish.simulator.league import kept_rates, rates_on_file

COMPONENT = "fitted_features"
# The Monday chain's step that runs this.
REFIT_JOB = "monday_chain.refit"
# How many games the check simulates: enough for the run checks to mean something, in a few seconds.
CHECK_SIMS = 200

Builder = Callable[..., Context]
Rates = Callable[..., LeagueRates]
Simulator = Callable[..., Run]


class RefitError(SwishError):
    """The week's fits failed their check."""


def league_rates(paths: Paths, rates: Rates, season: int, *, afresh: bool = False) -> LeagueRates:
    """The league's rates over one finished season's regular season, the ones stage 2 is run with
    everywhere: in the backtests, from the command line, by the run queue and here.

    Kept rates are read from their file, with no database opened, unless ``rates`` is a stand-in, which
    is always asked. Rates that have to be counted are counted from the working copy, which holds every
    game of a season that has ended, so the live database is never held for the seconds a season's count
    takes. Only where there is no working copy yet, or it is behind this checkout's migrations, are they
    counted on a visit of their own.
    """
    if rates is kept_rates and not afresh and (kept := rates_on_file(paths, season)) is not None:
        return kept
    with ExitStack() as opened:
        try:
            db = opened.enter_context(read_copy(paths))
        except DatabaseError:
            db = opened.enter_context(visit(paths))
        return rates(db, paths, season, afresh=afresh)


@dataclass(frozen=True)
class Refit:
    """What one refit found: the week, its version, how many fits are kept for it, the game it was
    tried on, and how long the check took. ``version`` is None where there was no game to try."""

    monday: date
    version: str | None
    fits: int
    game_id: str | None
    seconds: float


def version_of(feature_set_id: str, monday: date) -> str:
    """The name of a week's fits in model.model_versions."""
    return f"ff_{feature_set_id}_{monday:%Y%m%d}"


def active_version(db: duckdb.DuckDBPyConnection) -> str | None:
    """The fits that last passed the Monday check."""
    found = db.execute(queries.ACTIVE_MODEL, [COMPONENT]).fetchone()
    return str(found[0]) if found else None


def _read_fits(runtime: Runtime, feature_set_id: str, monday: date) -> int:
    """Read every fit kept for a week back from its file, and count them."""
    folder = week_folder(runtime.paths, feature_set_id, monday)
    files = sorted(folder.glob("*.pickle")) if folder.is_dir() else []
    for file in files:
        try:
            with file.open("rb") as kept:
                pickle.load(kept)
        except Exception as error:
            raise RefitError(f"The fit kept at {file} can't be read: {error}") from error
    return len(files)


def refit(
    runtime: Runtime,
    now: datetime,
    *,
    build: Builder = live_context,
    rates: Rates = kept_rates,
    simulator: Simulator = simulate,
) -> Refit:
    """Check the fits of the week ``now`` is in, and make them the active version.

    Raises RefitError where the check fails. Nothing is made active then.
    """
    paths, settings = runtime.paths, runtime.settings
    registry = read_registry(settings.features)
    stage = settings.jobs.runs.stage
    monday = refit_day(now)
    began = time.monotonic()
    with visit(paths) as db:
        game = db.execute(queries.NEXT_GAME, [now]).fetchone()
        if game is None:
            return Refit(monday, None, 0, None, time.monotonic() - began)
        game_id, season = str(game[0]), int(game[1])
        record_feature_set(db, paths, registry, runtime.checkout.commit, now)
    # The features are built from a snapshot, as a live run's are. On a Monday whose morning update had
    # no game to build, this is what fits the whole week, which takes minutes, and the react lane and the
    # UI need the database meanwhile.
    try:
        with read_snapshot(paths) as db:
            context = build(db, paths, registry, game_id, now, stage=stage)
    except SwishError as error:
        raise RefitError(
            f"The features of game {game_id} can't be built with the week's fits: {error}"
        ) from error
    # Counted again, after the visit: last week's corrections reach them, and the count never holds
    # the live database.
    try:
        league = league_rates(paths, rates, season - 1, afresh=True) if stage > 1 else None
    except SwishError as error:
        raise RefitError(f"The league's rates of {season - 1} can't be counted: {error}") from error
    fits = _read_fits(runtime, registry.feature_set_id, monday)
    try:
        run = simulator(
            context,
            RunSettings(stage=stage, sims=CHECK_SIMS, run_type="what_if"),
            settings.simulator.at_stage(stage),
            league=league,
            code_commit=runtime.checkout.commit,
        )
    except SwishError as error:
        raise RefitError(f"Game {game_id} can't be simulated with the week's fits: {error}") from error
    if not run.record.checks_passed:
        broken = ", ".join(
            name for name, failed in run.record.checks.items() if isinstance(failed, int) and failed
        )
        raise RefitError(f"Game {game_id}, simulated with the week's fits, fails the run checks: {broken}.")
    seconds = time.monotonic() - began
    version = version_of(registry.feature_set_id, monday)
    folder = week_folder(paths, registry.feature_set_id, monday)
    metrics: dict[str, Any] = {
        "fits": fits,
        "checked_on": game_id,
        "check_sims": CHECK_SIMS,
        "stage": stage,
        "seconds": round(seconds, 1),
    }
    with visit(paths) as db, transaction(db):
        db.execute(queries.RETIRE_MODELS, [COMPONENT, version])
        db.execute(queries.DELETE_MODEL, [version])
        db.execute(
            queries.INSERT_MODEL,
            [
                version, COMPONENT, registry.feature_set_id, monday - timedelta(days=1),
                runtime.checkout.commit, folder.relative_to(paths.data).as_posix(),
                json.dumps(metrics, sort_keys=True), now,
            ],
        )  # fmt: skip
    return Refit(monday, version, fits, game_id, seconds)
