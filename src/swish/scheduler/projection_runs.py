"""Run projections: the run lane's job that works through the run queue.

The design is in the Scheduler tab, under "When projections are run", and in the Database tab's
"Projection runs". What was chosen is in docs/decisions/2026-12-19-the-run-queue.md, and why several
games are played at once in docs/decisions/2026-12-29-several-games-at-once.md.

Cron starts the run lane every minute, and this is its first job. It takes the requests in the
queue's order until none is waiting or it has worked as long as it may. Each goes through these
steps. The job itself does all but the simulation, one thing at a time, while a crew of processes
plays up to ``games_at_once`` games (``swish.scheduler.crew``):

1. **Two short visits to the database, and the work between them.** The request is taken and marked
   running. Then, with the database closed, the league's rates are read from their file, or counted
   from the working copy, and the game's features are built at the request's cutoff with the week's
   kept fits. The features and the overrides in force are read from a snapshot, a copy made that
   moment (``swish.db.read_snapshot``). The second visit reads the game's last run.
2. **Changed or not.** A news run of a game whose inputs are those of its last run is skipped: the
   request is closed with a message, and nothing is simulated. A scored run is always made.
3. **The simulation**, by the crew, which never opens the database, so the react lane and the UI
   never wait for it. The job takes the next request meanwhile. A game with a run under way isn't
   taken again until that has ended, since its next run is held against it.
4. **A visit to price it** and close the request with the run's ID. The run's folder is kept under
   ``runs/`` first. The pricer writes the run's row, its projections and its edges.
5. **The shadow run**, of a scored run with an override in it: the game simulated once more from the
   same features and the same seed, with what the user entered by hand left out. The two are scored
   side by side the next morning, which is how it is known whether the overrides help. It is never
   shown as the game's projection. One that can't be made is said so and fails nothing. It waits
   until every scored run that is due has started, and the request stays open until it is priced. A
   job that may start no more, as while a deploy waits, gives up the shadow runs it still owes.

A what-if request goes before every other, since somebody waits for it on the Game page. It names a
live run and some draft overrides, and the game is played again as that run was, at its stage, from the
data of its cutoff and with its seed, with the drafts beside the run's own overrides. So what differs is
the drafts and not the draws. It is played twice. The **first look** is one block of games, priced and
shown within seconds while the request stays open. The whole run has the same first block, and takes its
place. Neither is ever a game's projection, and neither has a shadow run. See
docs/decisions/2026-12-30-what-if-runs.md.

Around a scored cutoff two more rules hold, so that the day's runs start as soon as they can. News of
a later day's game waits until the cutoff's runs have been asked for. And a job that finds nothing to
do doesn't end at once: it stands by for ``stand_by_seconds``, since cron would start the next one
only at the next minute.

A request that fails is closed as failed with the reason, and the next one is taken. A request the
lane was stopped on is taken up again by the next start, once, unless its run was made and priced
before the stop. Then it is closed as done.
"""

import fcntl
import hashlib
import json
import logging
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import duckdb

from swish.collectors import planner
from swish.common import Clock, Runtime, SwishError, held
from swish.db import read_snapshot, visit
from swish.features import Context, Registry, live_context, read_registry, record_feature_set, refit_day
from swish.overrides import MODEL_TYPES, Override, for_game, open_drafts
from swish.pricer.price import Priced, price_run
from swish.pricer.store import read_run
from swish.scheduler import queries, queue, refit, request_runs
from swish.scheduler.crew import Crew, Playing, Simulator, Task
from swish.scheduler.queue import Request
from swish.simulator import LeagueRates, Run, RunRecord, RunSettings, files, simulate
from swish.simulator.league import kept_rates
from swish.simulator.record import LIVE, PRELIMINARY, SHADOW, WHAT_IF

log = logging.getLogger(__name__)

# Where a run's record keeps the name of what it was given, which the next request of its game is
# held against.
INPUTS = "inputs"

Builder = Callable[..., Context]
Rates = Callable[..., LeagueRates]

# With a place free and games still being played, the queue is looked at again this often. What is
# asked for meanwhile doesn't wait for one of them to end.
LOOK_AGAIN_SECONDS = 10.0
# A job that stands by looks at the queue's file this often. The file is read without a visit.
STAND_BY_LOOK_SECONDS = 2.0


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
    # The live run a what-if run is compared with. None for any other request.
    changes: RunRecord | None = None


@dataclass
class _UnderWay:
    """A request that has been taken and whose game is being played."""

    ready: _Ready
    playing: Playing
    # The scored run a shadow run is compared with. None for the run itself.
    base: RunRecord | None = None
    # The first games of a what-if run, shown while the rest are played.
    first_look: bool = False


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
    versions: Mapping[str, str],
    stale: Mapping[str, Any] | None,
) -> str:
    """A name for everything a run's simulated games come from: what the context gives it, whatever
    the cutoff, the league's rates, the overrides in force, the number of games and the code. Two
    runs of a game with the same name would draw the same games.

    The fitted models' versions and the names of what was out of date are in it as well. They change no
    draw, but the run's record holds them. So a run made with fits that weren't checked yet is made
    again once they pass, and the game's newest run stops saying that they haven't."""
    whole = {
        "context": context.inputs_hash,
        "league": hashlib.sha256(league.written().encode("utf-8")).hexdigest() if league else None,
        "override_ids": list(override_ids),
        "sims": sims,
        "code_commit": code_commit,
        "versions": dict(versions),
        "stale": sorted(stale or ()),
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


def _override_ids(db: duckdb.DuckDBPyConnection, request: Request) -> tuple[int, ...]:
    """The overrides that change something in a request's run: those in force at its cutoff, and a what-if
    run's drafts, each in place of the saved one of its player and type.

    One that changes nothing isn't recorded and asks for no shadow run: one the lineups file has
    overtaken, or one of a type no model reads yet, which can't be saved but could be put in the table
    by hand."""
    drafts = open_drafts(db, request.override_ids) if request.override_ids else []
    tried = {(one.player_id, one.override_type) for one in drafts}
    saved = [
        one.override_id
        for one in for_game(db, request.game_id, request.cutoff_at)
        if one.override_type in MODEL_TYPES
        and not one.is_overtaken
        and (one.player_id, one.override_type) not in tried
    ]
    return tuple(sorted([*saved, *(one.override_id for one in drafts)]))


def _cannot_try(
    request: Request, base: RunRecord | None, drafts: Sequence[Override]
) -> tuple[str, str] | None:
    """How a what-if request ends that can't be run, and what is said of it. None for one that can."""
    if base is None or base.game_id != request.game_id or base.run_type != LIVE:
        return queue.FAILED, f"There is no live run {request.base_run_id} of this game to compare it with."
    if not drafts or len(drafts) < len(request.override_ids):
        return queue.SKIPPED, "Its changes were saved or dropped before it was run."
    return None


def _unlike(base: RunRecord, feature_set_id: str, commit: str | None, versions: dict[str, str]) -> list[str]:
    """What a run is made with that the run it is compared with wasn't, so that part of the difference
    between the two may not come from the change."""
    return [
        name
        for name, then, now in (
            ("code", base.code_commit, commit),
            ("features", base.feature_set_id, feature_set_id),
            *((f"{part} fits", base.model_versions.get(part), now) for part, now in versions.items()),
        )
        if then != now
    ]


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
    crew: Crew | None = None,
) -> Worked:
    """Work through the run queue. ``build``, ``rates`` and ``simulator`` are the feature builder,
    the league's kept rates and the simulator, which a test puts its own in place of. ``crew`` is
    who plays the games: ``games_at_once`` processes with that simulator, unless it is given."""
    with _only_one(runtime) as mine:
        if not mine:
            return Worked(busy=True)
        with crew or Crew(runtime.settings.jobs.runs.games_at_once, simulator) as players:
            return _Shift(runtime, clock, build, rates, players).work()


class _Shift:
    """One start of the job: what it works with, the games under way, and what it has done."""

    def __init__(self, runtime: Runtime, clock: Clock, build: Builder, rates: Rates, crew: Crew) -> None:
        self.runtime, self.clock = runtime, clock
        self.paths, self.settings = runtime.paths, runtime.settings
        self.rules = runtime.settings.jobs.runs
        self.build, self.rates, self.crew = build, rates, crew
        self.registry: Registry = read_registry(runtime.settings.features)
        self.began, self.started_at = _seconds(), clock.now()
        self.worked = Worked()
        self.under_way: list[_UnderWay] = []
        # The shadow runs still to be played, each as what it is given and the run it is compared with.
        self.shadows: deque[tuple[_Ready, RunRecord]] = deque()
        # The league's rates of each season a game of this start was run with.
        self.leagues: dict[int, LeagueRates] = {}
        # Whether the queue is other than the react lane last wrote it down.
        self.changed = False
        # The first visit puts back what a stopped run lane left running.
        self.first = True
        # A scored cutoff is near and its runs haven't all been asked for, as the last look found.
        self.cutoff_near = False

    def work(self) -> Worked:
        while True:
            for one in [one for one in self.under_way if one.playing.done]:
                self._land(one)
            if len(self.under_way) < self.crew.size and (self._take() or self._play_shadow()):
                continue
            if self.under_way:
                self.crew.wait([one.playing for one in self.under_way], LOOK_AGAIN_SECONDS)
            elif not self._stand_by():
                break
        if self.changed or self.shadows:
            with visit(self.paths) as db:
                self._give_up_shadows(db)
                self._write_down(db)
        return self.worked

    def _write_down(self, db: duckdb.DuckDBPyConnection) -> None:
        """Write the queue's file as the queue stands now."""
        queue.write_summary(self.paths, queue.summary(db, self.clock.now()))
        self.changed = False

    def _may_start_more(self) -> bool:
        """Whether the job may start anything more: nothing holds this copy, and it hasn't worked as long
        as it may."""
        return not held(self.paths) and _seconds() - self.began < self.rules.stop_after_seconds

    def _ended(self, request: Request, outcome: str, words: str) -> None:
        self.worked.ended[outcome] += 1
        self.worked.lines.append(f"{request.words.capitalize()}: {words}.")

    # Taking a request.

    def _take(self) -> bool:
        """Take the next request, and hand its game to the crew if it is to be simulated. False where
        there is none to take, or the job may take no more."""
        if not self._may_start_more():
            self.cutoff_near = False
            return False
        failed: str | None = None
        season: int | None = None
        base: RunRecord | None = None
        with visit(self.paths) as db:
            now = self.clock.now()
            if self.first:
                self.first = False
                left = queue.recover(db, now)
                self.changed = bool(left.again or left.closed)
                for again in left.again:
                    self.worked.lines.append(
                        f"Taking up {again.words} again: the run lane stopped while it ran."
                    )
                for closed in left.closed:
                    self._ended(closed, closed.status, _words_of_recovered(closed))
            if queue.expire_late_scored(db, now, timedelta(minutes=self.rules.late_after_minutes)):
                self.changed = True
            self.cutoff_near = queue.scored_to_come(
                db, now, timedelta(minutes=self.rules.start_within_minutes)
            )
            request = queue.claim_next(db, now, besides=self._games(), news_before=self._news_before(now))
            if request is None:
                return False
            self.changed = True
            if request.kind == queue.WHAT_IF:
                base = read_run(db, request.base_run_id or "")
                cannot = _cannot_try(request, base, open_drafts(db, request.override_ids))
                if cannot is not None:
                    queue.finish(db, request.request_id, cannot[0], now, message=cannot[1])
                    self._ended(request, *cannot)
                    return True
            try:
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
        if season is not None and self._stage(base) > 1:
            try:
                if season - 1 not in self.leagues:
                    self.leagues[season - 1] = refit.league_rates(self.paths, self.rates, season - 1)
                league = self.leagues[season - 1]
            except SwishError as error:
                failed = f"The league's rates of {season - 1} couldn't be read: {error}"
                with visit(self.paths) as db:
                    queue.finish(db, request.request_id, queue.FAILED, self.clock.now(), message=failed)
        if failed is not None:
            self._ended(request, queue.FAILED, failed)
            return True
        self._get_ready(request, league, base)
        return True

    def _stage(self, base: RunRecord | None) -> int:
        """The stage a game is played at: that of the run it is compared with, or the one of the day."""
        return self.rules.stage if base is None else base.stage_number

    def _games(self) -> set[str]:
        """The games with a run under way or a shadow run still to be played."""
        return {one.ready.request.game_id for one in self.under_way} | {
            ready.request.game_id for ready, _ in self.shadows
        }

    def _news_before(self, now: datetime) -> datetime | None:
        """A news request is taken only of a game that tips before this. None for any game."""
        if self.shadows:
            # No news: the scored runs that are due go first, and then the shadow runs.
            return now
        return queue.eastern_day(now)[1] if self.cutoff_near else None

    def _get_ready(self, request: Request, league: LeagueRates | None, base: RunRecord | None) -> None:
        """Build a request's features and hand its game to the crew, or close a news request of a game
        that hasn't changed. ``base`` is the run a what-if run is compared with."""
        commit = self.runtime.checkout.commit
        sims = self.settings.simulator.sims
        try:
            # Building takes seconds, and many more on a busy laptop, so it reads a copy and keeps
            # nobody waiting. The request was asked for before the copy is made, so all its cutoff sees
            # is there.
            with read_snapshot(self.paths) as db:
                context = self.build(
                    db, self.paths, self.registry, request.game_id, request.cutoff_at,
                    stage=self._stage(base), alongside=queue.others_at_cutoff(db, request),
                    drafts=request.override_ids if base else (),
                )  # fmt: skip
                override_ids = _override_ids(db, request)
                versions, stale = _stale_inputs(
                    self.runtime, db, self.registry.feature_set_id, request.cutoff_at
                )
                if base is not None:
                    unlike = _unlike(base, context.feature_set_id, commit, versions)
                    if unlike:
                        stale = {**(stale or {}), "compared_with": _UNLIKE.format(" and ".join(unlike))}
            inputs = inputs_of(context, league, override_ids, sims, commit, versions, stale)
        except SwishError as error:
            words = f"Its features couldn't be built: {error}"
            with visit(self.paths) as db:
                queue.finish(db, request.request_id, queue.FAILED, self.clock.now(), message=words)
            self._ended(request, queue.FAILED, words)
            return
        with visit(self.paths) as db:
            now = self.clock.now()
            if base is not None:
                # Looked at when the request was taken as well. The user may have saved or dropped the
                # changes while the features were built, and a run of what was left of them would be shown
                # as a run of them all.
                cannot = _cannot_try(request, base, open_drafts(db, request.override_ids))
                if cannot is not None:
                    queue.finish(db, request.request_id, cannot[0], now, message=cannot[1])
                    self._ended(request, *cannot)
                    return
            record_feature_set(db, self.paths, self.registry, commit, now)
            last_run, last_inputs = _last_inputs(db, request.game_id)
            unchanged = request.kind == queue.NEWS and last_inputs == inputs
            if unchanged:
                words = f"Nothing the game depends on has changed since run {last_run}."
                queue.finish(db, request.request_id, queue.SKIPPED, now, message=words)
        if unchanged:
            self._ended(request, queue.SKIPPED, words)
            return
        ready = _Ready(request, context, league, override_ids, versions, stale, inputs, base)
        if base is not None:
            self._play_what_if(ready, base, first_look=True)
            return
        label = request.kind if request.scored else None
        self._play(ready, RunSettings(stage=self.rules.stage, run_type=LIVE, cutoff_label=label))

    def _stand_by(self) -> bool:
        """Wait, with nothing else to do, for the runs of a cutoff that is near to be asked for. True
        once the queue's file has a scored or a what-if request waiting, and False where there is no
        such cutoff or the job has stood by long enough. The next minute's start then takes over."""
        if self.cutoff_near and self.changed:
            # The file may still have the requests this job took as waiting. Read like that it would send
            # the job to the database every two seconds, for requests that aren't there.
            with visit(self.paths) as db:
                self._write_down(db)
        until = self.started_at + timedelta(seconds=self.rules.stand_by_seconds)
        while self.cutoff_near and self.clock.now() < until:
            self.clock.sleep(STAND_BY_LOOK_SECONDS)
            if held(self.paths):
                return False
            summary = queue.read_summary(self.paths) or {}
            # News that waits may be a later day's, which isn't taken now, so it wakes nobody.
            if any(
                one["status"] == queue.WAITING and one["kind"] in (*queue.SCORED, queue.WHAT_IF)
                for one in summary.get("open", [])
            ):
                return True
        return False

    # Playing a game.

    def _play(
        self, ready: _Ready, how: RunSettings, base: RunRecord | None = None, first_look: bool = False
    ) -> None:
        task = Task(
            ready.context,
            how,
            self.settings.simulator.at_stage(how.stage),
            ready.league,
            self.runtime.checkout.commit,
            self.clock,
        )
        self.under_way.append(_UnderWay(ready, self.crew.play(task), base, first_look))

    def _play_what_if(self, ready: _Ready, base: RunRecord, first_look: bool) -> None:
        """Play a what-if run, or its first block of games alone, which are those the whole run begins
        with."""
        config = self.settings.simulator
        how = RunSettings(
            stage=base.stage_number,
            sims=min(config.block_size, base.n_sims) if first_look else base.n_sims,
            run_type=WHAT_IF,
            seed=base.seed,
            base_run_id=base.run_id,
        )
        self._play(ready, how, first_look=first_look)

    def _play_shadow(self) -> bool:
        """Play the next shadow run that is owed: the scored run made again with its overrides left
        out, from the same features and with the same seed, so that what differs between the two is
        the overrides and not the draws. False where none is owed, or the job may start no more."""
        if not self.shadows or not self._may_start_more():
            return False
        ready, base = self.shadows.popleft()
        context = ready.context.without_overrides()
        without = replace(
            ready,
            context=context,
            override_ids=(),
            inputs=inputs_of(
                context,
                ready.league,
                (),
                self.settings.simulator.sims,
                self.runtime.checkout.commit,
                ready.model_versions,
                ready.stale_inputs,
            ),
        )
        how = RunSettings(
            stage=self.rules.stage,
            run_type=SHADOW,
            cutoff_label=base.cutoff_label,
            seed=base.seed,
            base_run_id=base.run_id,
        )
        self._play(without, how, base)
        return True

    def _give_up_shadows(self, db: duckdb.DuckDBPyConnection) -> None:
        """Close the requests whose shadow run is still owed when the job stops. The run each was asked
        for is made and priced, and stands."""
        lacking = f"{queue.NO_SHADOW}: the run lane had to stop first."
        while self.shadows:
            ready, base = self.shadows.popleft()
            self._close(db, ready.request, base, None, lacking)
            self._ended(ready.request, queue.DONE, f"made, but {_lower(lacking)}")

    # Once it has been played.

    def _land(self, one: _UnderWay) -> None:
        if one.base is not None:
            self._land_shadow(one, one.base)
        elif one.first_look:
            self._land_first_look(one)
        else:
            self._land_run(one)

    def _land_first_look(self, one: _UnderWay) -> None:
        """Keep and price a what-if run's first games, give the request their run, and have the rest
        played. A first look that can't be shown is passed over: the whole run says what is wrong."""
        ready, request = one.ready, one.ready.request
        try:
            run = self.crew.run_of(one.playing)
            if run is None:
                return
            record = self._keep(ready, run, preliminary=True)
            with visit(self.paths) as db:
                priced = price_run(
                    db, self.paths, self.settings.pricer, run.simulations, record, self.clock.now(),
                    record.code_commit,
                )  # fmt: skip
                problem = _failed_checks(record, priced)
                if problem is None:
                    queue.note_run(db, request.request_id, record.run_id)
        except Exception as error:
            if not isinstance(error, SwishError):
                log.exception("The first look at %s broke.", request.words)
            problem = str(error)
        self.under_way.remove(one)
        if problem is not None:
            log.warning("%s has no first look: %s", request.words.capitalize(), problem)
        if ready.changes is not None:
            self._play_what_if(ready, ready.changes, first_look=False)

    def _land_run(self, one: _UnderWay) -> None:
        """Keep and price a request's run and close the request, or leave it open for its shadow
        run, with the run it has. A run that couldn't be priced is in its folder and has no row, so the
        request names it only in its message."""
        ready, request = one.ready, one.ready.request
        record: RunRecord | None = None
        problem: str | None = None
        owes_shadow = closed = False
        try:
            run = self.crew.run_of(one.playing)
            if run is None:
                return
            record = self._keep(ready, run)
            with visit(self.paths) as db:
                priced = price_run(
                    db, self.paths, self.settings.pricer, run.simulations, record, self.clock.now(),
                    record.code_commit,
                )  # fmt: skip
                problem = _failed_checks(record, priced)
                owes_shadow = problem is None and request.scored and bool(ready.override_ids)
                if owes_shadow:
                    queue.note_run(db, request.request_id, record.run_id)
                else:
                    self._close(db, request, None if priced.failed else record, problem)
                    closed = True
        except SwishError as error:
            problem = f"It couldn't be run: {error}"
        except Exception as error:
            # Anything else is a fault in the code. The request is closed so the queue moves on, and the
            # fault is in the job's log.
            log.exception("%s broke.", request.words.capitalize())
            problem = f"It broke: {type(error).__name__}: {error}"
        self.under_way.remove(one)
        if owes_shadow and record is not None and problem is None:
            self.shadows.append((ready, record))
            return
        if not closed:
            with visit(self.paths) as db:
                self._close(db, request, None, problem)
        self._ended(request, queue.FAILED if problem else queue.DONE, problem or "made")

    def _land_shadow(self, one: _UnderWay, base: RunRecord) -> None:
        """Keep a shadow run, price it against the snapshots of the run it is compared with, and close
        their request. One that couldn't be made is said in the request's message, and the run
        itself stands."""
        request = one.ready.request
        kept: tuple[Run, RunRecord] | None = None
        lacking: str | None = None
        try:
            run = self.crew.run_of(one.playing)
            if run is None:
                return
            kept = run, self._keep(one.ready, run)
        except SwishError as error:
            lacking = f"{queue.NO_SHADOW}: {error}"
        except Exception as error:
            log.exception("The shadow run of %s broke.", base.run_id)
            lacking = f"{queue.NO_SHADOW}: {type(error).__name__}: {error}"
        self.under_way.remove(one)
        with visit(self.paths) as db:
            if kept is not None:
                lacking = _price_shadow(self.runtime, self.clock, db, *kept)
            if lacking is not None:
                log.warning("%s: %s", request.words.capitalize(), lacking)
            self._close(db, request, base, None, lacking)
        and_so = "and once more without its overrides" if lacking is None else f"but {_lower(lacking)}"
        self._ended(request, queue.DONE, f"made, {and_so}")

    def _keep(self, ready: _Ready, run: Run, preliminary: bool = False) -> RunRecord:
        """Keep a run's folder. Gives its record as the folder has it. A what-if run says whether it is
        the first look, ``preliminary``, or the whole of it."""
        look = {} if ready.changes is None else {PRELIMINARY: preliminary}
        record = replace(
            run.record,
            request_id=ready.request.request_id,
            override_ids=ready.override_ids,
            model_versions={**run.record.model_versions, **ready.model_versions},
            stale_inputs=ready.stale_inputs,
            checks={**run.record.checks, INPUTS: ready.inputs, **look},
        )
        return files.read_record(files.keep(self.paths, run.simulations, record, run.adjustments))

    def _close(
        self,
        db: duckdb.DuckDBPyConnection,
        request: Request,
        record: RunRecord | None,
        problem: str | None,
        lacking: str | None = None,
    ) -> None:
        queue.finish(
            db, request.request_id, queue.FAILED if problem else queue.DONE, self.clock.now(),
            run_id=None if record is None else record.run_id, message=problem or lacking,
        )  # fmt: skip


def _lower(sentence: str) -> str:
    """A sentence as the end of another."""
    return sentence[0].lower() + sentence[1:].rstrip(".")


def _words_of_recovered(request: Request) -> str:
    """What the job says of a request it closed because the run lane had stopped on it."""
    if request.status != queue.DONE:
        return _lower(request.message or request.status)
    made = "made before the run lane stopped"
    return made if request.message is None else f"{made}, but {_lower(request.message)}"


def _failed_checks(record: RunRecord, priced: Priced) -> str | None:
    """What a run says of the checks it fails, its own or the pricer's. None for one that passes."""
    if not record.checks_passed:
        broken = [name for name, count in record.checks.items() if type(count) is int and count]
        return f"Run {record.run_id} fails the run checks: {', '.join(broken)}"
    if priced.failed:
        broken = [one.name for one in priced.failed]
        return f"Run {record.run_id} fails the pricing checks: {', '.join(broken)}"
    return None


# What a what-if run says where more than the change sets it apart from the run it is compared with.
_UNLIKE = (
    "It was made with other {} than the run it is compared with, so not all of the difference between them "
    "comes from the change."
)


def _price_shadow(
    runtime: Runtime, clock: Clock, db: duckdb.DuckDBPyConnection, run: Run, record: RunRecord
) -> str | None:
    """Write a shadow run's row and its projections, and price it against the snapshots of the run it
    is compared with. Gives what went wrong, or None. The pricer writes in one transaction, so one that
    breaks or fails the pricing checks leaves nothing behind, and the request can still be closed in the
    same visit."""
    try:
        priced = price_run(
            db, runtime.paths, runtime.settings.pricer, run.simulations, record, clock.now(),
            record.code_commit,
        )  # fmt: skip
    except SwishError as error:
        return f"{queue.NO_SHADOW}: {error}"
    except Exception as error:
        log.exception("Pricing the shadow run %s broke.", record.run_id)
        return f"{queue.NO_SHADOW}: {type(error).__name__}: {error}"
    failed = _failed_checks(record, priced)
    return None if failed is None else f"{queue.NO_SHADOW}: {failed}"
