"""Which job a lane should start next: due and not done.

Everything here is worked out from the jobs file, the run log and the time. Nothing is stored, so the
daily run, catch-up after days asleep and a retry are all the same rule:

- **A daily job** is due for a day from its time on that day, Eastern, until the run log shows it done
  for that day. After days asleep it is due for each day it missed, oldest first.
- **A job that failed** is tried again after each wait in the jobs file, counted from when it failed.
  After the last one it is given up until its time comes round the next day, when it gets a fresh set
  of tries.
- **A weekly job** is a daily job with a day of the week. It is due for the last time that day came,
  so after a Monday asleep it runs on the next morning the laptop is awake, once.
- **A job that doesn't catch up** is due for today only, from its time on. A day the laptop slept
  through is not made up.
- **A job that waits for another** starts once the other is done for the same day. If the other is
  given up, the job is skipped, and one line in the run log says so.
- **A job due every minute** is simply started each time cron starts its lane.

A try a person made with ``swish run`` counts when it succeeds and is ignored when it fails, so trying
something by hand never uses up the scheduler's own tries.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Literal

from swish.common import EASTERN, JobSettings, JobsSettings, Lane
from swish.common.settings import WEEKDAYS
from swish.scheduler.run_log import Run, Trigger

Standing = Literal["not_due", "done", "running", "due", "waiting", "given_up", "skipped", "to_skip"]


@dataclass(frozen=True)
class Step:
    """One job for one day, and where it stands now."""

    job_name: str
    job: JobSettings
    # The day a daily job is for. Empty for a job due every minute.
    target: date | None
    due_at: datetime
    standing: Standing
    # For a job that is due: which try this is and why it starts.
    attempt: int = 1
    trigger: Trigger = "schedule"
    # For a job that is waiting on a retry: when it is tried again.
    retry_at: datetime | None = None
    # For a job that is waiting, skipped or about to be: the job it waits for.
    held_by: str | None = None


def clock_time(text: str) -> time:
    """A time in the jobs file, written HH:MM."""
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def due_time(job: JobSettings, target: date) -> datetime:
    """When a daily job is due for a day: its time on that day, Eastern."""
    assert job.at is not None
    return datetime.combine(target, clock_time(job.at), tzinfo=EASTERN)


def latest_round(job: JobSettings, now: datetime) -> date:
    """The day a daily job's time last came round: today once it has, or else yesterday."""
    today = now.astimezone(EASTERN).date()
    return today if now >= due_time(job, today) else today - timedelta(days=1)


def runs_on(job: JobSettings, day: date) -> bool:
    """Whether a daily job is due for this day. A weekly job is due for one day of the week."""
    return job.on is None or WEEKDAYS[day.weekday()] == job.on


def latest_target(job: JobSettings, now: datetime) -> date:
    """The newest day a daily job is due for. For a weekly job that is the last time its day came."""
    day = latest_round(job, now)
    while not runs_on(job, day):
        day -= timedelta(days=1)
    return day


class _Rules:
    def __init__(self, jobs: JobsSettings, runs: Sequence[Run], now: datetime, first_day: date) -> None:
        self.jobs = jobs
        self.now = now
        self.first_day = first_day
        self.by_key: dict[tuple[str, date | None], list[Run]] = {}
        for run in runs:
            self.by_key.setdefault((run.job_name, run.target), []).append(run)
        self.known: dict[tuple[str, date], Step] = {}

    def targets(self, job: JobSettings) -> list[date]:
        """The days a daily job is due for, oldest first."""
        latest = latest_target(job, self.now)
        if not job.catch_up:
            today = self.now.astimezone(EASTERN).date()
            return [latest] if latest == today and latest >= self.first_day else []
        if job.on is not None:
            # A weekly job that was missed runs once, for its latest day, however long the gap was.
            return [latest] if latest >= self.first_day else []
        earliest = max(self.first_day, latest - timedelta(days=self.jobs.daily.catch_up_days))
        return [earliest + timedelta(days=n) for n in range((latest - earliest).days + 1)]

    def step(self, name: str, target: date) -> Step:
        key = (name, target)
        if key not in self.known:
            self.known[key] = self._step(name, target)
        return self.known[key]

    def _step(self, name: str, target: date) -> Step:
        job = self.jobs.jobs[name]
        due_at = due_time(job, target)

        base = Step(job_name=name, job=job, target=target, due_at=due_at, standing="not_due")

        def standing(
            value: Standing,
            attempt: int = 1,
            trigger: Trigger = "schedule",
            retry_at: datetime | None = None,
            held_by: str | None = None,
        ) -> Step:
            return replace(
                base, standing=value, attempt=attempt, trigger=trigger, retry_at=retry_at, held_by=held_by
            )

        if self.now < due_at or target < self.first_day:
            return standing("not_due")
        runs = self.by_key.get((name, target), [])
        if any(run.done for run in runs):
            return standing("done")
        if any(run.status == "running" for run in runs):
            return standing("running")

        # This round of tries began when the job's time last came round. That is every day for a
        # weekly job too, so one that failed on Monday gets fresh tries on Tuesday morning.
        round_began = due_time(job, latest_round(job, self.now))
        this_round = [run for run in runs if run.started_at >= round_began]

        waiting_for: str | None = None
        for other in job.waits_for:
            theirs = self.step(other, target).standing
            if theirs in ("given_up", "skipped", "to_skip"):
                if any(run.status == "skipped" for run in this_round):
                    return standing("skipped", held_by=other)
                return standing("to_skip", held_by=other, attempt=self._attempt(runs))
            if theirs != "done" and waiting_for is None:
                waiting_for = other
        if waiting_for is not None:
            return standing("waiting", held_by=waiting_for)

        failures = [run for run in this_round if run.failed and run.trigger != "manual"]
        attempt = self._attempt(runs)
        if not failures:
            trigger: Trigger = "schedule"
            if any(run.failed and run.trigger != "manual" for run in runs):
                trigger = "retry"
            elif target < latest_round(job, self.now):
                trigger = "catch_up"
            return standing("due", attempt=attempt, trigger=trigger)
        waits = self.jobs.daily.retry_after_seconds
        if len(failures) > len(waits):
            return standing("given_up")
        last = failures[-1]
        # A job whose lane was killed or ran out of time did nothing wrong itself, so it doesn't wait.
        wait = 0.0 if last.interrupted or last.status == "timed_out" else waits[len(failures) - 1]
        retry_at = (last.finished_at or last.started_at) + timedelta(seconds=wait)
        if self.now >= retry_at:
            return standing("due", attempt=attempt, trigger="retry")
        return standing("waiting", retry_at=retry_at)

    @staticmethod
    def _attempt(runs: Sequence[Run]) -> int:
        return 1 + sum(1 for run in runs if run.status != "skipped")


def daily_steps(jobs: JobsSettings, runs: Sequence[Run], now: datetime, first_day: date) -> list[Step]:
    """Every daily job for every day it could be due for, with where each stands.

    The order is the order a lane works in: the oldest day first, and within a day the order of the
    jobs file. ``runs`` must hold every lane's runs since the oldest of those days.
    """
    rules = _Rules(jobs, runs, now, first_day)
    steps: list[Step] = []
    for name, job in jobs.jobs.items():
        if job.due == "daily":
            steps.extend(rules.step(name, target) for target in rules.targets(job))
    order = {name: place for place, name in enumerate(jobs.jobs)}
    return sorted(steps, key=lambda step: (step.target or date.min, order[step.job_name]))


def next_step(
    jobs: JobsSettings, lane: Lane, runs: Sequence[Run], now: datetime, first_day: date
) -> Step | None:
    """The next daily job for this lane to start, or to write down as skipped. None when there is none."""
    for step in daily_steps(jobs, runs, now, first_day):
        if step.job.lane == lane and step.standing in ("due", "to_skip"):
            return step
    return None


def minute_jobs(jobs: JobsSettings, lane: Lane) -> list[str]:
    """The lane's jobs that are due every minute, in the order of the jobs file."""
    return [name for name, job in jobs.jobs.items() if job.lane == lane and job.due == "every_minute"]


def earliest_day(jobs: JobsSettings, now: datetime) -> date:
    """The oldest day whose runs ``daily_steps`` needs. A weekly job is due for the last time its day
    came, which can be a week ago whatever the catch-up days say."""
    today = now.astimezone(EASTERN).date()
    days = jobs.daily.catch_up_days + 1
    if any(job.on is not None for job in jobs.jobs.values()):
        days = max(days, len(WEEKDAYS))
    return today - timedelta(days=days)
