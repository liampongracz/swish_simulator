"""The four lanes. Cron starts each one every minute, and each start works out for itself what to do.

One start of a lane, in order:

1. **Paused?** While the lane's pause file exists, the start writes its heartbeat and ends.
2. **Already working?** A lane holds a lock file while it works. A start that finds it held writes its
   heartbeat and ends at once, so a slow job is never run twice at the same time.
3. **What was left unfinished?** A run with no end in the run log belongs to a start that was killed.
   It is closed as failed, which makes its job due again.
4. **The jobs due every minute**, each once, in the order of the jobs file.
5. **The daily jobs**, for as long as one is due: the oldest day first, then the order of the jobs file.
   Between jobs the lane looks again at the pause file, at the hold a deploy puts on the live copy, and
   at its time limit.

A lane that works past its time limit ends itself. The job it was running is logged as timed out and is
due again at the lane's next start. The program ends even where that can't be logged, as on a full disk: a
lane that lived on would hold its lock for good, and each minute's start would call it busy.

Each job's command runs inside the lane's own program, through the same ``swish`` command a person
types. Nothing is started in a second program, so a test can hand a lane a clock it sets and replay a
whole day in seconds.
"""

import contextlib
import fcntl
import functools
import io
import json
import logging
import os
import threading
import time
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import IO, Literal, Protocol

import typer
import typer.core

from swish.common import (
    EASTERN,
    Clock,
    JobSettings,
    Lane,
    Paths,
    Runtime,
    SwishError,
    collecting_report,
    held,
    is_paused,
    read_heartbeat,
)
from swish.db import visit_log
from swish.scheduler import awake, due, run_log
from swish.scheduler.run_log import Run, Status, Trigger

log = logging.getLogger(__name__)

# What a lane's program ends with when it reaches its time limit.
TIMED_OUT_CODE = 124
# How long a lane at its time limit may take to log the job it stops. Then it ends without.
LOG_TIME_OUT_WITHIN = 10.0

LaneState = Literal["worked", "busy", "paused", "held", "out_of_time"]

# Reading what a lane left is in ``swish.common``, since the UI reads it too.
heartbeat = read_heartbeat
paused = is_paused


class SchedulerError(SwishError):
    """A job or a lane was asked for that the jobs file doesn't have."""


class JobRunner(Protocol):
    def __call__(self, runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
        """Run one swish command, sending what it prints to ``log``. Returns its exit code."""
        ...


@dataclass
class LaneReport:
    """What one start of a lane did."""

    lane: Lane
    state: LaneState
    # Every run this start wrote to the run log, with the unfinished ones it closed first.
    runs: list[Run] = field(default_factory=list)


@functools.cache
def _swish_command() -> typer.core.TyperGroup:
    """The whole ``swish`` command, built the first time a job needs it and kept for the next.

    Building it reads every command's options and takes tens of milliseconds, which a lane would
    otherwise pay for every job it runs. The command keeps nothing between runs: each run gets a
    context of its own. It is the same command for as long as the program lasts, as ``swish.cli.app``
    is, so a test changes what a command reads, such as ``new_clock``, and not the command's function.
    """
    # Imported here because swish.cli gathers every component's commands, the scheduler's among them.
    from swish.cli import create_app

    command = typer.main.get_command(create_app())
    assert isinstance(command, typer.core.TyperGroup), "swish has commands of its own, so it is a group."
    return command


def run_in_process(runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
    """Run a swish command inside this program, with the runtime the lane already started with."""
    swish = _swish_command()
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        try:
            result = swish.main(args=list(command), prog_name="swish", standalone_mode=False, obj=runtime)
        except SystemExit as stop:
            return stop.code if isinstance(stop.code, int) else int(stop.code is not None)
        except typer.Abort:
            print("Stopped.", file=log)
            return 1
        except SwishError as error:
            print(error, file=log)
            return 1
        except Exception as error:
            # A command line that makes no sense is an error with its own message and exit code.
            show, code = getattr(error, "show", None), getattr(error, "exit_code", None)
            if callable(show) and isinstance(code, int):
                show(file=log)
                return code
            traceback.print_exc(file=log)
            return 1
    return result if isinstance(result, int) else 0


def _try_lock(handle: IO[str]) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _beat(runtime: Runtime, lane: Lane, now: datetime, state: str) -> None:
    """Write the lane's heartbeat: whole, or not at all, so a reader never sees half of one.

    The caller has already checked that this environment's lanes folder may be written to.
    """
    file = runtime.paths.lane_heartbeat_file(lane)
    record = {"at": now.isoformat(), "state": state, "pid": os.getpid(), "commit": runtime.checkout.commit}
    temporary = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(record) + "\n", encoding="utf-8")
    temporary.replace(file)


def pause(paths: Paths, lane: Lane, now: datetime, note: str = "") -> bool:
    """Pause a lane. A job it is running is left to finish. Returns False if it was paused already."""
    file = paths.writable(paths.lane_pause_file(lane))
    if file.exists():
        return False
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"Paused at {now.astimezone(EASTERN):%Y-%m-%d %H:%M} Eastern. {note}".strip() + "\n")
    return True


def resume(paths: Paths, lane: Lane) -> bool:
    """Let a lane work again. Returns False if it wasn't paused."""
    file = paths.writable(paths.lane_pause_file(lane))
    if not file.exists():
        return False
    file.unlink()
    return True


@dataclass
class _Job:
    """A job the lane is running now."""

    name: str
    settings: JobSettings
    target: date | None
    due_at: datetime | None
    attempt: int
    trigger: Trigger
    began: datetime
    command: list[str]
    log: IO[str]
    # None until its start line is written. A job due every minute gets one only if it has
    # something to say, so a minute with nothing to do leaves no line. Until then what it prints is
    # kept in memory, and it moves to the run's log file with the start line.
    run: Run | None = None


def _last_line(text: str, limit: int = 300) -> str | None:
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()[:limit]
    return None


def _nothing() -> None:
    return None


class LaneWork:
    """One start of a lane that got the lock."""

    def __init__(
        self,
        runtime: Runtime,
        clock: Clock,
        lane: Lane,
        runner: JobRunner,
        environ: Mapping[str, str] | None,
        end_program: Callable[[int], None],
    ) -> None:
        self.runtime = runtime
        self.paths = runtime.paths
        self.jobs = runtime.settings.jobs
        self.clock = clock
        self.lane: Lane = lane
        self.runner = runner
        self.environ = environ
        self.end_program = end_program
        self.began = clock.now()
        self.limit = timedelta(seconds=self.jobs.lanes[lane].time_limit_seconds)
        self.written: list[Run] = []
        self.current: _Job | None = None
        # Held while a run's end is written, so the time limit and the job never both write one.
        self.ending = threading.Lock()
        # Sets the time limit's timer. It does nothing outside ``time_limit``.
        self.arm: Callable[[], None] = _nothing

    # The time limit.

    @contextlib.contextmanager
    def time_limit(self) -> Iterator[None]:
        """While this lasts, the program ends itself if the lane is still working when its limit passes.

        The limit is counted from the lane's start. The timer is only set once a job starts, so a start
        with nothing to do costs nothing.
        """
        started = time.monotonic()
        timer: threading.Timer | None = None

        def arm() -> None:
            nonlocal timer
            if timer is None:
                left = self.limit.total_seconds() - (time.monotonic() - started)
                timer = threading.Timer(max(left, 0.0), self.time_out)
                timer.daemon = True
                timer.start()

        self.arm = arm
        try:
            yield
        finally:
            self.arm = _nothing
            if timer is not None:
                timer.cancel()

    def time_out(self) -> None:
        """Log the job that is running as timed out, then end the program where it stands.

        The program ends whatever becomes of the log. The disk may be full. Or what stopped the job may
        stop this too: the job's own thread can hold the lock on its log file while it waits to write to
        it. So the log is written in a thread of its own, which gets ``LOG_TIME_OUT_WITHIN`` seconds. A
        job with no end in the log is closed by the lane's next start.
        """
        mine = False
        try:
            # Still held while the program ends, so the job's own thread writes and starts nothing more.
            mine = self.ending.acquire(timeout=LOG_TIME_OUT_WITHIN)
            if mine and self.current is not None:
                writing = threading.Thread(target=self._log_time_out, args=(self.current,), daemon=True)
                writing.start()
                writing.join(LOG_TIME_OUT_WITHIN)
        finally:
            self.end_program(TIMED_OUT_CODE)
            # Only a test's program is still here.
            if mine:
                self.ending.release()

    def _log_time_out(self, job: _Job) -> None:
        minutes = self.limit.total_seconds() / 60
        message = f"The {self.lane} lane reached its time limit of {minutes:g} minutes."
        try:
            self._end(job, "timed_out", message=message)
        except Exception:
            log.exception("%s The end of %s couldn't be logged.", message, job.name)

    def out_of_time(self) -> bool:
        return self.clock.now() - self.began >= self.limit

    # Writing the run log.

    def _start(self, job: _Job) -> Run:
        """Write the job's start line, if it has none yet, and open its log file."""
        if job.run is not None:
            return job.run
        job.run = run_log.start(
            self.paths,
            job_name=job.name,
            lane=self.lane,
            target=job.target,
            due_at=job.due_at,
            attempt=job.attempt,
            trigger=job.trigger,
            started_at=job.began,
            code_commit=self.runtime.checkout.commit,
        )
        assert job.run.log_path is not None
        file = self.paths.writable(self.paths.data / job.run.log_path)
        file.parent.mkdir(parents=True, exist_ok=True)
        for_day = f", for {job.target.isoformat()}" if job.target else ""
        header = (
            f"swish {' '.join(job.command)}\n"
            f"Job {job.name}{for_day}, try {job.attempt}, run {job.run.run_id}, "
            f"started {job.began.astimezone(EASTERN):%Y-%m-%d %H:%M:%S} Eastern by the {self.lane} lane.\n\n"
        )
        printed = job.log.getvalue() if isinstance(job.log, io.StringIO) else ""
        job.log = file.open("a", encoding="utf-8", buffering=1)
        job.log.write(header + printed)
        return job.run

    def _end(
        self,
        job: _Job,
        status: Status,
        rows: int | None = None,
        message: str | None = None,
        otherwise: str | None = None,
    ) -> Run:
        """Write the job's end. A job that ended badly and gave no message gets the last line it printed,
        or ``otherwise`` if it printed nothing."""
        run = self._start(job)
        if message is None and status != "success":
            job.log.flush()
            file = self.paths.data / (run.log_path or "")
            printed = file.read_text(encoding="utf-8", errors="replace").split("\n\n", 1)[-1]
            message = _last_line(printed) or otherwise
        ended = run_log.finish(
            run, finished_at=self.clock.now(), status=status, rows_written=rows, message=message
        )
        self.written.append(ended)
        self.current = None
        # Last, since it is only the job's own words, and it can wait on a thread that is stuck writing.
        job.log.flush()
        return ended

    # Running jobs.

    def run_job(
        self,
        name: str,
        target: date | None,
        *,
        due_at: datetime | None,
        attempt: int,
        trigger: Trigger,
        always_logged: bool,
    ) -> Run | None:
        """Run one job's command. Returns its run, or None for a quiet minute that left no line."""
        settings = self.jobs.jobs[name]
        began = self.clock.now()
        day = target if target is not None else began.astimezone(EASTERN).date()
        job = _Job(
            name=name,
            settings=settings,
            target=target,
            due_at=due_at,
            attempt=attempt,
            trigger=trigger,
            began=began,
            command=[word.replace("{date}", day.isoformat()) for word in settings.command],
            log=io.StringIO(),
        )
        self.arm()
        if always_logged:
            # A daily job can take hours, and the laptop must not sleep under it. A job due every
            # minute is over in a moment.
            awake.hold_while_running()
        try:
            return self._run(job, always_logged)
        finally:
            job.log.close()

    def _run(self, job: _Job, always_logged: bool) -> Run | None:
        """Run a job's command and write down how it went, as ``run_job`` says."""
        with self.ending:
            self.current = job
            if always_logged:
                self._start(job)
        with collecting_report() as report, visit_log.working_on(job.name):
            code = self.runner(self.runtime, job.command, job.log)
        with self.ending:
            if code != 0:
                said_nothing = f"Its command ended with code {code} and printed nothing."
                return self._end(job, "failed", report.rows, report.message, said_nothing)
            if report.partial:
                return self._end(job, "partial", report.rows, report.message)
            if always_logged or report.rows or report.message:
                return self._end(job, "success", report.rows, report.message)
            self.current = None
            return None

    def skip(self, step: due.Step) -> Run:
        """Write down that a job was skipped because the job it waits for did not succeed."""
        now = self.clock.now()
        run = run_log.start(
            self.paths,
            job_name=step.job_name,
            lane=self.lane,
            target=step.target,
            due_at=step.due_at,
            attempt=step.attempt,
            trigger="schedule",
            started_at=now,
            code_commit=self.runtime.checkout.commit,
            with_log=False,
        )
        ended = run_log.finish(
            run,
            finished_at=now,
            status="skipped",
            message=f"It waits for {step.held_by}, which did not succeed.",
        )
        self.written.append(ended)
        return ended

    def stopped(self) -> LaneState | None:
        """Why the lane should start nothing more, or None if it may carry on."""
        if paused(self.paths, self.lane):
            return "paused"
        if held(self.paths, self.environ):
            return "held"
        if self.out_of_time():
            return "out_of_time"
        return None

    def close_unfinished(self) -> None:
        """Close the run a killed start of this lane left open. A lane runs one job at a time and closes
        what it finds before it starts another, so that run is the lane's last. It is in the lane's newest
        file, which is older than the days read here after a long time asleep or paused."""
        since = due.earliest_day(self.jobs, self.began)
        runs = run_log.read(self.paths, since)
        last = run_log.last_file(self.paths, self.lane)
        if last is not None and last not in run_log.files(self.paths, since):
            runs = run_log.read_file(last) + runs
        self.written.extend(run_log.close_unfinished(runs, self.lane, self.began))

    def work(self) -> LaneState:
        """Everything one start of the lane does once it holds the lock."""
        self.close_unfinished()
        first_day = run_log.first_day(self.paths, self.began.astimezone(EASTERN).date())
        for name in due.minute_jobs(self.jobs, self.lane):
            if (why := self.stopped()) is not None:
                return why
            self.run_job(
                name, None, due_at=self.clock.now(), attempt=1, trigger="schedule", always_logged=False
            )
        while True:
            if (why := self.stopped()) is not None:
                return why
            now = self.clock.now()
            runs = run_log.read(self.paths, due.earliest_day(self.jobs, now))
            step = due.next_step(self.jobs, self.lane, runs, now, first_day)
            if step is None:
                return "worked"
            if step.standing == "to_skip":
                self.skip(step)
            else:
                self.run_job(
                    step.job_name,
                    step.target,
                    due_at=step.due_at,
                    attempt=step.attempt,
                    trigger=step.trigger,
                    always_logged=True,
                )


def _end_program(code: int) -> None:
    os._exit(code)


def _check_lane(runtime: Runtime, lane: str) -> None:
    if lane not in runtime.settings.jobs.lanes:
        names = ", ".join(runtime.settings.jobs.lanes)
        raise SchedulerError(f"There is no lane called {lane}. The lanes are {names}.")


def run_lane(
    runtime: Runtime,
    clock: Clock,
    lane: Lane,
    *,
    runner: JobRunner = run_in_process,
    environ: Mapping[str, str] | None = None,
    end_program: Callable[[int], None] = _end_program,
) -> LaneReport:
    """One start of a lane, as cron makes every minute. It never waits: a lane that is busy is left alone."""
    _check_lane(runtime, lane)
    paths = runtime.paths
    paths.writable(paths.lanes).mkdir(parents=True, exist_ok=True)
    now = clock.now()
    if paused(paths, lane):
        _beat(runtime, lane, now, "paused")
        return LaneReport(lane, "paused")
    with paths.lane_lock_file(lane).open("a") as lock:
        if not _try_lock(lock):
            _beat(runtime, lane, now, "busy")
            return LaneReport(lane, "busy")
        _beat(runtime, lane, now, "working")
        work = LaneWork(runtime, clock, lane, runner, environ, end_program)
        with work.time_limit():
            state = work.work()
        return LaneReport(lane, state, work.written)


def run_by_hand(
    runtime: Runtime,
    clock: Clock,
    job_name: str,
    target: date | None = None,
    *,
    runner: JobRunner = run_in_process,
    say: Callable[[str], None] = lambda _line: None,
    end_program: Callable[[int], None] = _end_program,
) -> Run:
    """Start one job now, under its lane's lock, whatever the run log says about it.

    If the lane is working, this waits for it to finish. A daily job is run for ``target``, or for
    today. The run is logged as started by hand.
    """
    jobs = runtime.settings.jobs
    if job_name not in jobs.jobs:
        raise SchedulerError(f"There is no job called {job_name}. The jobs are: {', '.join(jobs.jobs)}.")
    job = jobs.jobs[job_name]
    lane = job.lane
    paths = runtime.paths
    paths.writable(paths.lanes).mkdir(parents=True, exist_ok=True)
    if job.due == "daily" and target is None:
        # A weekly job is run for the last time its day came, so that the run counts for the week.
        target = (
            clock.now().astimezone(EASTERN).date() if job.on is None else due.latest_target(job, clock.now())
        )
    if job.due != "daily" and target is not None:
        raise SchedulerError(f"{job_name} is due every minute, so it takes no date.")
    with paths.lane_lock_file(lane).open("a") as lock:
        if not _try_lock(lock):
            say(f"The {lane} lane is working. Waiting for it to finish.")
            fcntl.flock(lock, fcntl.LOCK_EX)
        work = LaneWork(runtime, clock, lane, runner, None, end_program)
        work.close_unfinished()
        # Only a daily job's tries are counted, so for any other the run log isn't read.
        earlier = [
            run
            for run in (run_log.read(paths, target) if target is not None else ())
            if run.job_name == job_name and run.target == target and run.status != "skipped"
        ]
        with work.time_limit():
            run = work.run_job(
                job_name,
                target,
                due_at=None,
                attempt=len(earlier) + 1,
                trigger="manual",
                always_logged=True,
            )
        assert run is not None
        return run


def log_file(paths: Paths, run: Run) -> Path | None:
    """Where a run's log file is, if it has one."""
    return paths.data / run.log_path if run.log_path else None
