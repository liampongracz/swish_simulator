"""The timed run: the pulls that happen at a set minute.

Injury reports, the lineups file and the referee page are in the day's plan beside the morning's pulls,
each with the minute it is due. A timed run fetches whichever of today's are due now and ends. It is
started every minute, by cron or by ``watch``, and each start works out afresh what is due, so a minute
that was skipped costs only the polls that belonged to it.

- **It never waits.** It reads the day's plan file and never the database. A pull whose host can't be
  asked yet without a long wait is left for a later run, and a failed request is not tried again
  within the run.
- **One at a time.** A timed run that starts while another is still working ends at once.
- **Today only.** What an earlier day still owes, such as injury reports from a night the laptop slept
  through, is caught up by the daily run.
"""

import fcntl
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from swish.collectors import planner, plans
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Fetcher, Job, Outcome
from swish.collectors.planner import Standing, Status
from swish.collectors.plans import DayPlan, PlannedPull
from swish.collectors.sources import schedule
from swish.common import Clock, DailySettings, Paths, TimedSettings

# A pull waits this long at most for its host's turn. With a longer wait ahead it is left for a later
# run, so that the referee page's ten-minute gap never holds up a poll of the lineups file.
MOST_WAIT_SECONDS = 10.0
# How soon a pull whose request failed is tried again, while it is still due.
LOOK_AGAIN_SECONDS = 30.0
# The longest a watch sleeps, so that pulls added to the plan meanwhile are not found late.
LONGEST_SLEEP_SECONDS = 900.0


@dataclass
class TimedReport:
    """What one timed run found and did."""

    today: date
    plan: DayPlan
    # Another timed run was still working, so this one did nothing.
    busy: bool = False
    # The pulls that were due, and those of them left for a later run because their host wasn't ready.
    due: tuple[PlannedPull, ...] = ()
    left: tuple[PlannedPull, ...] = ()
    ended: list[tuple[PlannedPull, Outcome]] = field(default_factory=list)
    # Where each of today's timed pulls stands after the run, by the pull's key.
    after: dict[str, Standing] = field(default_factory=dict)
    # When a run next has something to do. None when today has no timed pull left.
    next_at: datetime | None = None

    @property
    def timed(self) -> list[PlannedPull]:
        return [pull for pull in self.plan.pulls if pull.timed]

    @property
    def polls_end_at(self) -> datetime | None:
        """When the last poll of the lineups file or the referee page runs out. None on a day without
        games."""
        return max((pull.expires_at for pull in self.timed if pull.expires_at is not None), default=None)

    def statuses(self) -> Counter[Status]:
        return Counter(standing.status for standing in self.after.values())


@contextmanager
def _only_one(paths: Paths) -> Iterator[bool]:
    """Hold the timed run's lock. Gives False, without waiting, when another run holds it."""
    file = paths.writable(paths.timed_run_lock_file)
    if not file.parent.is_dir():
        raise CollectorError(f"The folder {file.parent} doesn't exist. Run `swish doctor` to create it.")
    with file.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def todays_plan(
    paths: Paths, today: date, rules: DailySettings, timed: TimedSettings, now: datetime, write: bool
) -> DayPlan:
    """Today's plan. If the daily run hasn't written one with timed pulls yet, it is planned here, from
    the newest saved schedule."""
    plan = plans.read_plan(paths, today)
    if plan is not None and any(pull.timed for pull in plan.pulls):
        return plan
    return planner.plan_day(paths, today, schedule.load_all(paths), rules, now, write=write, timed=timed)


def _in_order(pulls: list[PlannedPull]) -> list[PlannedPull]:
    """Polls first, because a poll that is late is lost. A report that is late is only late."""
    return sorted(pulls, key=lambda pull: (pull.expires_at is None, pull.due_at, pull.pull_id))


def _next_run_at(paths: Paths, result: TimedReport, fetcher: Fetcher, now: datetime) -> datetime | None:
    """When a run next has something to do: the earliest time one of today's timed pulls can be tried.

    For most pulls that is the time they come due. A pull that is due already is waiting for something
    else: for its host, if the host can't be asked yet, or for a short pause after a try that failed.
    """
    tried = {pull.key for pull, _ in result.ended}
    ready: dict[str, datetime | None] = {}
    times: list[datetime] = []
    for pull in result.timed:
        standing = result.after[pull.key]
        if standing.status.final or standing.next_try_at is None:
            continue
        at = standing.next_try_at
        if at <= now:
            host = planner.job_for(paths, pull).request.host
            if host not in ready:
                ready[host] = fetcher.ready_at(host)
            free_at = ready[host]
            if free_at is not None and free_at > now + timedelta(seconds=MOST_WAIT_SECONDS):
                at = free_at
            elif pull.key in tried:
                at = now + timedelta(seconds=LOOK_AGAIN_SECONDS)
        times.append(at)
    return min(times, default=None)


def run(
    paths: Paths,
    rules: DailySettings,
    timed: TimedSettings,
    fetcher: Fetcher,
    clock: Clock,
    *,
    dry_run: bool = False,
    report: Callable[[PlannedPull, Outcome], None] | None = None,
) -> TimedReport:
    """Fetch today's timed pulls that are due now, and return what happened.

    With ``dry_run`` nothing is fetched and nothing is written. ``report`` hears of each pull as it ends.
    """
    now = clock.now()
    today = planner.collecting_day(now, rules)
    with _only_one(paths) as free:
        if not free:
            plan = todays_plan(paths, today, rules, timed, now, write=False)
            return TimedReport(today=today, plan=plan, busy=True)
        plan = todays_plan(paths, today, rules, timed, now, write=not dry_run)
        result = TimedReport(today=today, plan=plan)
        before = planner.standings(paths, plan, rules, now)
        due = _in_order([pull for pull in plan.pulls if pull.timed and before[pull.key].due(now)])
        result.due = tuple(due)

        jobs: list[Job] = []
        owner: dict[int, PlannedPull] = {}
        left: list[PlannedPull] = []
        for pull in due:
            job = planner.job_for(paths, pull)
            ready_at = fetcher.ready_at(job.request.host)
            if ready_at is not None and ready_at > now + timedelta(seconds=MOST_WAIT_SECONDS):
                left.append(pull)
                continue
            jobs.append(job)
            owner[pull.pull_id] = pull
        result.left = tuple(left)

        if jobs and not dry_run:

            def ended(outcome: Outcome) -> None:
                pull_id = outcome.job.pull.pull_id
                assert pull_id is not None
                pull = owner[pull_id]
                attempt = planner.attempt_of(outcome, pull_id, clock.now())
                if attempt is not None:
                    plans.record_attempt(paths, today, attempt)
                result.ended.append((pull, outcome))
                if report is not None:
                    report(pull, outcome)

            fetcher.run(jobs, ended)

        now = clock.now()
        standings = planner.standings(paths, plan, rules, now)
        result.after = {pull.key: standings[pull.key] for pull in result.timed}
        result.next_at = _next_run_at(paths, result, fetcher, now)
        return result


def watch(
    paths: Paths,
    rules: DailySettings,
    timed: TimedSettings,
    fetcher: Fetcher,
    clock: Clock,
    *,
    report: Callable[[PlannedPull, Outcome], None] | None = None,
    on_start: Callable[[TimedReport, datetime], None] | None = None,
    on_run: Callable[[TimedReport], None] | None = None,
) -> list[TimedReport]:
    """Do a timed run whenever a pull comes due, until the day's last poll has run out.

    On a day without games only injury reports are due, and the watch runs until the collecting day
    ends. ``on_start`` hears the first run and the time the watch will end, and ``on_run`` each run.
    """
    runs: list[TimedReport] = []
    day: date | None = None
    while True:
        result = run(paths, rules, timed, fetcher, clock, report=report)
        day = day or result.today
        if result.today != day:
            break
        runs.append(result)
        until = result.polls_end_at or planner.day_start(day + timedelta(days=1), rules)
        if len(runs) == 1 and on_start is not None:
            on_start(result, until)
        if on_run is not None:
            on_run(result)
        now = clock.now()
        if now >= until:
            break
        # While another run holds the lock, this one looks again shortly.
        look_again = now + timedelta(seconds=LOOK_AGAIN_SECONDS)
        wake = look_again if result.busy else (result.next_at or until)
        wake = min(wake, until, now + timedelta(seconds=LONGEST_SLEEP_SECONDS))
        clock.sleep(max((wake - now).total_seconds(), 1.0))
    return runs
