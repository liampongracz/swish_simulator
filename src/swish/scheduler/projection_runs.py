"""Run projections: the run lane's job that works through the run queue.

The design is in the Scheduler tab, under "When projections are run", and in the Database tab's
"Projection runs". What was chosen is in docs/decisions/2026-12-19-the-run-queue.md.

Cron starts the run lane every minute, and this is its first job. It takes one request at a time,
in the queue's order, until none is waiting or it has worked as long as it may:

1. **Two visits to the database.** The request is taken and marked running. Between the visits
   the league's rates are read from their file, or counted from the working copy, which never
   holds the live database. Then the game's features are built at the request's cutoff with the
   week's kept fits, and the overrides in force and the game's last run are read.
2. **Changed or not.** A news run of a game whose inputs are those of its last run is skipped: the
   request is closed with a message, and nothing is simulated. A scored run is always made.
3. **The simulation**, with the database closed, so the react lane and the UI never wait for it.
   The run's folder is kept under ``runs/``.
4. **A visit to price it.** The pricer writes the run's row, its projections and its edges.
5. **The shadow run**, of a scored run with an override in it: the game simulated once more from the
   same features and the same seed, with what the user entered by hand left out. The two are scored
   side by side the next morning, which is how it is known whether the overrides help. It is never
   shown as the game's projection. One that can't be made is said so and fails nothing.
6. **A last visit** prices the shadow run, if there is one, and closes the request with the run's ID.

A request that fails is closed as failed with the reason, and the next one is taken. A request the
lane was stopped on is taken up again by the next start, once.
"""

import fcntl
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import duckdb

from swish.collectors import planner
from swish.common import Clock, Runtime, SwishError, held
from swish.db import visit
from swish.features import Context, read_registry, record_feature_set
from swish.features.builder import live_context
from swish.features.known import refit_day
from swish.overrides import MODEL_TYPES, for_game
from swish.pricer.price import Priced, price_run
from swish.pricer.store import read_run
from swish.scheduler import queries, queue, refit, request_runs
from swish.scheduler.queue import Request
from swish.simulator import LeagueRates, Run, RunRecord, RunSettings, files, simulate
from swish.simulator.league import kept_rates
from swish.simulator.record import LIVE, SHADOW

log = logging.getLogger(__name__)

# Where a run's record keeps the name of what it was given, which the next request of its game is
# held against.
INPUTS = "inputs"

Builder = Callable[..., Context]
Rates = Callable[..., LeagueRates]
Simulator = Callable[..., Run]


def _seconds() -> float:
    """The job's own clock: how long it has worked, which a test puts its own in place of."""
    return time.monotonic()


@dataclass
class Worked:
    """What one start of the job did: how each request it took ended, and what it wrote down."""

    ended: Counter[str] = field(default_factory=Counter)
    lines: list[str] = field(default_factory=list)
    # Another program was working through the queue, so this one took nothing.
    busy: bool = False

    @property
    def runs(self) -> int:
        return self.ended[queue.DONE]

    @property
    def failed(self) -> int:
        return self.ended[queue.FAILED]

    @property
    def message(self) -> str | None:
        """What the run log says of this start. None for one that found nothing waiting."""
        words = [
            f"{count} {word}"
            for word, count in (
                ("made", self.ended[queue.DONE]),
                ("unchanged", self.ended[queue.SKIPPED]),
                ("failed", self.ended[queue.FAILED]),
            )
            if count
        ]
        return ", ".join(words) or None


@dataclass(frozen=True)
class _Ready:
    """What the first visit hands the simulation. ``override_ids`` are the overrides in force that
    change something in the run. A note isn't among them, so saving one never makes a game be run
    again, and neither is one the lineups file has overtaken, which the features leave out."""

    request: Request
    context: Context
    league: LeagueRates | None
    override_ids: tuple[int, ...]
    model_versions: dict[str, str]
    stale_inputs: dict[str, Any] | None
    inputs: str


@contextmanager
def _only_one(runtime: Runtime) -> Iterator[bool]:
    """Hold the queue's lock for the block. Gives False where another program holds it: the run lane
    and a person's `swish run projection_runs` must not both take requests, since each would put
    back the request the other is running."""
    file = runtime.paths.writable(runtime.paths.run_queue_lock_file)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def inputs_of(
    context: Context,
    league: LeagueRates | None,
    override_ids: tuple[int, ...],
    sims: int,
    code_commit: str | None,
) -> str:
    """A name for everything a run's simulated games come from: what the context gives it, whatever
    the cutoff, the league's rates, the overrides in force, the number of games and the code. Two
    runs of a game with the same name would draw the same games."""
    whole = {
        "context": context.inputs_hash,
        "league": hashlib.sha256(league.written().encode("utf-8")).hexdigest() if league else None,
        "override_ids": list(override_ids),
        "sims": sims,
        "code_commit": code_commit,
    }
    return hashlib.sha256(json.dumps(whole, sort_keys=True).encode("utf-8")).hexdigest()[:32]


def _stale_inputs(
    runtime: Runtime, db: duckdb.DuckDBPyConnection, feature_set_id: str, cutoff: datetime
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """The fitted models a run reads, and what it reads that is out of date: features from before
    the day's morning update, and fits that haven't passed the week's check. Each is looked for only
    where the job that makes it is on the jobs list."""
    jobs = runtime.settings.jobs.jobs
    stale: dict[str, Any] = {}
    if request_runs.UPDATE_JOB in jobs:
        day = planner.collecting_day(cutoff, runtime.settings.collectors.daily)
        if request_runs.update_finished(runtime.paths, day) is None:
            stale["features"] = f"The morning update of {day.isoformat()} hadn't finished."
    versions: dict[str, str] = {}
    active = refit.active_version(db)
    if active is not None:
        versions[refit.COMPONENT] = active
    if refit.REFIT_JOB in jobs:
        wanted = refit.version_of(feature_set_id, refit_day(cutoff))
        if active != wanted:
            stale[refit.COMPONENT] = (
                f"The fits of the week of {refit_day(cutoff).isoformat()} haven't passed the Monday "
                f"check. The last that did are {active or 'none'}."
            )
    return versions, stale or None


def _last_inputs(db: duckdb.DuckDBPyConnection, game_id: str) -> tuple[str | None, str | None]:
    """The game's newest live run that passed its checks, and the name of what it was given."""
    found = db.execute(queries.NEWEST_RUN_OF_GAME, [game_id]).fetchone()
    record = read_run(db, str(found[0])) if found else None
    if record is None:
        return None, None
    given = record.checks.get(INPUTS)
    return record.run_id, str(given) if given is not None else None


def run_projections(
    runtime: Runtime,
    clock: Clock,
    *,
    build: Builder = live_context,
    rates: Rates = kept_rates,
    simulator: Simulator = simulate,
) -> Worked:
    """Work through the run queue. ``build``, ``rates`` and ``simulator`` are the feature builder,
    the league's kept rates and the simulator, which a test puts its own in place of."""
    paths, settings = runtime.paths, runtime.settings
    rules = settings.jobs.runs
    commit = runtime.checkout.commit
    worked = Worked()
    began = _seconds()
    with _only_one(runtime) as mine:
        if not mine:
            worked.busy = True
            return worked
        registry = read_registry(settings.features)
        # Whether the queue is other than the react lane last wrote it down.
        changed = False
        first = True
        # The league's rates of each season a game of this start was run with.
        leagues: dict[int, LeagueRates] = {}
        while not held(paths) and _seconds() - began < rules.stop_after_seconds:
            ready: _Ready | None = None
            skipped: str | None = None
            failed: str | None = None
            season: int | None = None
            with visit(paths) as db:
                now = clock.now()
                if first:
                    first = False
                    for again in queue.recover(db, now):
                        changed = True
                        worked.lines.append(
                            f"Taking up {again.words} again: the run lane stopped while it ran."
                        )
                if queue.expire_late_scored(db, now, timedelta(minutes=rules.late_after_minutes)):
                    changed = True
                request = queue.claim_next(db, now)
                if request is None:
                    break
                changed = True
                try:
                    if request.kind == queue.WHAT_IF:
                        raise SwishError("What-if runs arrive with the overrides page.")
                    game = db.execute(queries.GAME_OF_REQUEST, [request.game_id]).fetchone()
                    if game is None:
                        raise SwishError(f"Game {request.game_id} isn't on the schedule.")
                    season = int(game[0])
                except SwishError as error:
                    failed = f"Its features couldn't be built: {error}"
                    queue.finish(db, request.request_id, queue.FAILED, now, message=failed)
            # Stage 2 reads the regular season before the game's, at every kind of game, as the
            # backtests do. Counting them, where they aren't kept, never holds the live database.
            league: LeagueRates | None = None
            if season is not None and rules.stage > 1:
                try:
                    if season - 1 not in leagues:
                        leagues[season - 1] = refit.league_rates(paths, rates, season - 1)
                    league = leagues[season - 1]
                except SwishError as error:
                    failed = f"The league's rates of {season - 1} couldn't be read: {error}"
                    season = None
                    with visit(paths) as db:
                        queue.finish(db, request.request_id, queue.FAILED, clock.now(), message=failed)
            if season is not None:
                with visit(paths) as db:
                    now = clock.now()
                    try:
                        record_feature_set(db, paths, registry, commit, now)
                        context = build(
                            db, paths, registry, request.game_id, request.cutoff_at, stage=rules.stage
                        )
                        # An override that changes nothing in the run isn't recorded and asks for no
                        # shadow: one the lineups file has overtaken, or one of a type no model reads
                        # yet, which can't be saved but could be put in the table by hand.
                        override_ids = tuple(
                            sorted(
                                one.override_id
                                for one in for_game(db, request.game_id, request.cutoff_at)
                                if one.override_type in MODEL_TYPES and not one.is_overtaken
                            )
                        )
                        versions, stale = _stale_inputs(
                            runtime, db, registry.feature_set_id, request.cutoff_at
                        )
                        inputs = inputs_of(context, league, override_ids, settings.simulator.sims, commit)
                        last_run, last_inputs = _last_inputs(db, request.game_id)
                        if request.kind == queue.NEWS and last_inputs == inputs:
                            skipped = f"Nothing the game depends on has changed since run {last_run}."
                            queue.finish(db, request.request_id, queue.SKIPPED, now, message=skipped)
                        else:
                            ready = _Ready(request, context, league, override_ids, versions, stale, inputs)
                    except SwishError as error:
                        failed = f"Its features couldn't be built: {error}"
                        queue.finish(db, request.request_id, queue.FAILED, now, message=failed)
            made = "made"
            if ready is not None:
                failed, shadow = _run(runtime, clock, ready, simulator)
                made = f"made{'' if shadow is None else f', {shadow}'}"
            outcome = queue.FAILED if failed else queue.SKIPPED if skipped else queue.DONE
            worked.ended[outcome] += 1
            worked.lines.append(f"{request.words.capitalize()}: {failed or skipped or made}.")
        if changed:
            with visit(paths) as db:
                queue.write_summary(paths, queue.summary(db, clock.now()))
    return worked


def _run(
    runtime: Runtime, clock: Clock, ready: _Ready, simulator: Simulator
) -> tuple[str | None, str | None]:
    """Simulate a request's game with the database closed, keep the run, price it, make its shadow
    run where it needs one, and close the request. Gives what went wrong, or None, and what became
    of the shadow run, or None where there was none to make."""
    paths, settings = runtime.paths, runtime.settings
    request = ready.request
    label = request.kind if request.scored else None
    record: RunRecord | None = None
    problem: str | None = None
    try:
        run, record = _kept(
            runtime, clock, ready, simulator,
            RunSettings(stage=settings.jobs.runs.stage, run_type=LIVE, cutoff_label=label),
        )  # fmt: skip
        with visit(paths) as db:
            priced = price_run(
                db, paths, settings.pricer, run.simulations, record, clock.now(), record.code_commit
            )
        problem = _failed_checks(record, priced)
    except SwishError as error:
        problem = f"It couldn't be run: {error}"
    except Exception as error:
        # Anything else is a fault in the code. The request is closed so the queue moves on, and the
        # fault is in the job's log.
        log.exception("%s broke.", request.words.capitalize())
        problem = f"It broke: {type(error).__name__}: {error}"
    shadow: tuple[Run, RunRecord] | None = None
    lacking: str | None = None
    wants_shadow = problem is None and record is not None and request.scored and bool(ready.override_ids)
    if wants_shadow and record is not None:
        shadow, lacking = _shadow_of(runtime, clock, ready, simulator, record)
    with visit(paths) as db:
        if shadow is not None:
            lacking = _price_shadow(runtime, clock, db, *shadow)
        if lacking is not None:
            log.warning("%s: %s", request.words.capitalize(), lacking)
        queue.finish(
            db, request.request_id, queue.FAILED if problem else queue.DONE, clock.now(),
            run_id=None if record is None else record.run_id, message=problem or lacking,
        )  # fmt: skip
    if not wants_shadow:
        return problem, None
    return problem, "and once more without its overrides" if lacking is None else f"but {_lower(lacking)}"


def _lower(sentence: str) -> str:
    """A sentence as the end of another."""
    return sentence[0].lower() + sentence[1:].rstrip(".")


def _kept(
    runtime: Runtime, clock: Clock, ready: _Ready, simulator: Simulator, how: RunSettings
) -> tuple[Run, RunRecord]:
    """Simulate a request's game and keep the run's folder. Gives the run, and its record as the
    folder has it."""
    run = simulator(
        ready.context,
        how,
        runtime.settings.simulator.at_stage(how.stage),
        league=ready.league,
        code_commit=runtime.checkout.commit,
        clock=clock,
    )
    record = replace(
        run.record,
        request_id=ready.request.request_id,
        override_ids=ready.override_ids,
        model_versions={**run.record.model_versions, **ready.model_versions},
        stale_inputs=ready.stale_inputs,
        checks={**run.record.checks, INPUTS: ready.inputs},
    )
    return run, files.read_record(files.keep(runtime.paths, run.simulations, record))


def _failed_checks(record: RunRecord, priced: Priced) -> str | None:
    """What a run says of the checks it fails, its own or the pricer's. None for one that passes."""
    if not record.checks_passed:
        broken = [name for name, count in record.checks.items() if isinstance(count, int) and count]
        return f"Run {record.run_id} fails the run checks: {', '.join(broken)}"
    if priced.failed:
        broken = [one.name for one in priced.failed]
        return f"Run {record.run_id} fails the pricing checks: {', '.join(broken)}"
    return None


# What a scored request says where its shadow run couldn't be made. The run itself stands.
_NO_SHADOW = "The run without its overrides couldn't be made"


def _shadow_of(
    runtime: Runtime, clock: Clock, ready: _Ready, simulator: Simulator, base: RunRecord
) -> tuple[tuple[Run, RunRecord] | None, str | None]:
    """The scored run ``base`` made again with its overrides left out: from the same features, with
    the same seed, so that what differs between the two is the overrides and not the draws. Gives
    the kept run, or why there is none."""
    settings = runtime.settings
    context = ready.context.without_overrides()
    without = replace(
        ready,
        context=context,
        override_ids=(),
        inputs=inputs_of(context, ready.league, (), settings.simulator.sims, runtime.checkout.commit),
    )
    how = RunSettings(
        stage=settings.jobs.runs.stage,
        run_type=SHADOW,
        cutoff_label=base.cutoff_label,
        seed=base.seed,
        base_run_id=base.run_id,
    )
    try:
        return _kept(runtime, clock, without, simulator, how), None
    except SwishError as error:
        return None, f"{_NO_SHADOW}: {error}"
    except Exception as error:
        log.exception("The shadow run of %s broke.", base.run_id)
        return None, f"{_NO_SHADOW}: {type(error).__name__}: {error}"


def _price_shadow(
    runtime: Runtime, clock: Clock, db: duckdb.DuckDBPyConnection, run: Run, record: RunRecord
) -> str | None:
    """Write a shadow run's row and its projections, and price it against the snapshots of the run it
    is compared with. Gives what went wrong, or None. The pricer writes in one transaction, so one
    that breaks leaves nothing behind, and the request can still be closed in the same visit."""
    try:
        priced = price_run(
            db, runtime.paths, runtime.settings.pricer, run.simulations, record, clock.now(),
            record.code_commit,
        )  # fmt: skip
    except SwishError as error:
        return f"{_NO_SHADOW}: {error}"
    except Exception as error:
        log.exception("Pricing the shadow run %s broke.", record.run_id)
        return f"{_NO_SHADOW}: {type(error).__name__}: {error}"
    failed = _failed_checks(record, priced)
    return None if failed is None else f"{_NO_SHADOW}: {failed}"
