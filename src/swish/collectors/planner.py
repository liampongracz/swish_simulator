"""The planner: which pulls should exist for a day, and where each one stands.

A collecting day starts at the time set in config/collectors.toml, 6:00 AM Eastern, and runs for 24
hours. Its plan lists the pulls due from then on:

- the schedule;
- the eight files of each game played the day before;
- a second pull of the files of each game played two days before, once the NBA has corrected them.

The daily run, catch-up after a gap and a run that was stopped are the same thing: plan each day from
the first one that isn't complete up to today, and fetch whatever is planned and not done.

Where a pull stands is worked out from files, never from memory:

- **done**: the archive holds a good copy for it. If that file is deleted, the pull is no longer done.
- **unchanged**: it was fetched and found the same as the last saved copy.
- **failed**: it was tried without success, and is tried again.
- **unavailable**: its response still failed its check a day after it first did, so the source has
  nothing for it.
- **missed**: its time passed before it succeeded.
- **pending**: none of those yet.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from swish.archive import saved_copy
from swish.collectors import plans
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Job, Outcome, Result
from swish.collectors.plans import Attempt, DayPlan, PlannedPull
from swish.collectors.sources import games, schedule
from swish.collectors.sources.schedule import Schedule
from swish.common import EASTERN, DailySettings, Paths


class Status(StrEnum):
    PENDING = "pending"
    DONE = "done"
    UNCHANGED = "unchanged"
    FAILED = "failed"
    MISSED = "missed"
    UNAVAILABLE = "unavailable"

    @property
    def final(self) -> bool:
        """Whether the pull is finished with, so that no run will try it again."""
        return self not in (Status.PENDING, Status.FAILED)


@dataclass(frozen=True)
class Standing:
    """Where one pull stands."""

    status: Status
    attempts: int = 0
    last_error: str | None = None
    finished_at: datetime | None = None
    # For a pull that isn't finished: the earliest time to try it.
    next_try_at: datetime | None = None

    def due(self, now: datetime) -> bool:
        """Whether a run at ``now`` should try the pull."""
        return not self.status.final and self.next_try_at is not None and self.next_try_at <= now


def day_start(day: date, rules: DailySettings) -> datetime:
    """When a collecting day starts."""
    return datetime.combine(day, time.fromisoformat(rules.starts_at), EASTERN)


def collecting_day(now: datetime, rules: DailySettings) -> date:
    """The collecting day that ``now`` falls in. Before the start time it is still the day before."""
    starts = time.fromisoformat(rules.starts_at)
    return (now.astimezone(EASTERN) - timedelta(hours=starts.hour, minutes=starts.minute)).date()


def wanted(day: date, schedules: Sequence[Schedule], rules: DailySettings) -> tuple[list[PlannedPull], bool]:
    """The pulls a day's plan should hold, and whether that list is settled.

    The list is settled when the schedule it was made from was fetched on or after the day's start and
    no game it covers is still being played. Until then a later run may find more.
    """
    start = day_start(day, rules)
    pulls = [schedule.planned(start, start + timedelta(days=1))]
    first, second = day - timedelta(days=1), day - timedelta(days=rules.repull_after_days)
    waiting = False
    for each in schedules:
        for game in each.games:
            if game.day not in (first, second):
                continue
            if game.finished:
                pulls.extend(games.planned(game, start, repull=game.day == second))
            elif game.in_progress:
                waiting = True
    fetched = [each.fetched_at for each in schedules if each.fetched_at is not None]
    fresh = bool(fetched) and max(fetched) >= start
    return pulls, fresh and not waiting


def plan_day(
    paths: Paths,
    day: date,
    schedules: Sequence[Schedule],
    rules: DailySettings,
    now: datetime,
    write: bool = True,
) -> DayPlan:
    """Plan one day: add what it should hold to its plan file, and return the plan.

    With ``write`` off nothing is written, and the pulls that would be new have no ID.
    """
    pulls, settled = wanted(day, schedules, rules)
    if write:
        return plans.write_plan(paths, day, pulls, settled, now)
    return plans.merged(plans.read_plan(paths, day), day, pulls, settled, now)


def judge(
    paths: Paths, pull: PlannedPull, attempts: Sequence[Attempt], rules: DailySettings, now: datetime
) -> Standing:
    """Work out where a pull stands, from its tries and from what the archive holds."""
    tried = sum(attempt.tries for attempt in attempts)
    held = [attempt for attempt in attempts if attempt.path and (paths.archive / attempt.path).is_file()]

    saved = [attempt for attempt in held if attempt.result == Result.SAVED]
    if saved:
        return Standing(Status.DONE, tried, finished_at=saved[-1].at)
    if pull.game_date is not None:
        # A file fetched outside the plan counts too, such as one from `swish collect games`.
        copy = saved_copy(paths, pull.archive_pull())
        if copy is not None and (pull.not_before is None or copy.fetched_at >= pull.not_before):
            return Standing(Status.DONE, tried, finished_at=copy.fetched_at)
    same = [attempt for attempt in held if attempt.result == Result.UNCHANGED]
    if same:
        return Standing(Status.UNCHANGED, tried, finished_at=same[-1].at)

    last_error = next((attempt.detail for attempt in reversed(attempts) if attempt.detail), None)
    if pull.expires_at is not None and now >= pull.expires_at:
        return Standing(Status.MISSED, tried, last_error, finished_at=pull.expires_at)
    turned_down = [attempt for attempt in attempts if attempt.result == Result.REJECTED]
    if turned_down:
        # Given up once it is turned down again a day or more after the first time. The last try decides
        # it, not the clock, so a pull is never given up on without a try a day later.
        give_up_from = turned_down[0].at + timedelta(seconds=rules.give_up_after_seconds)
        if pull.expires_at is None and turned_down[-1].at >= give_up_from:
            return Standing(Status.UNAVAILABLE, tried, last_error, finished_at=turned_down[-1].at)
        again = turned_down[-1].at + timedelta(seconds=rules.retry_turned_down_seconds)
        return Standing(Status.FAILED, tried, last_error, next_try_at=max(again, pull.due_at))
    # A pull whose saved file has since been deleted has tries and no failure. It is simply due again.
    failed = any(attempt.result == Result.FAILED for attempt in attempts)
    return Standing(Status.FAILED if failed else Status.PENDING, tried, last_error, next_try_at=pull.due_at)


def standings(paths: Paths, plan: DayPlan, rules: DailySettings, now: datetime) -> dict[str, Standing]:
    """Where each pull of a plan stands, by the pull's key."""
    attempts = plans.read_attempts(paths, plan.day)
    return {
        pull.key: judge(paths, pull, attempts.get(pull.pull_id, []) if pull.pull_id else [], rules, now)
        for pull in plan.pulls
    }


def is_complete(paths: Paths, plan: DayPlan, rules: DailySettings, now: datetime) -> bool:
    """Whether a day needs nothing more: its plan is settled and every pull is at its final status."""
    return plan.settled and all(each.status.final for each in standings(paths, plan, rules, now).values())


def first_open_day(paths: Paths, today: date, rules: DailySettings, now: datetime) -> date:
    """The first day that isn't complete, which is where a run starts. Today, if every day before is.

    Days within ``recheck_days`` are checked against the archive, so a file deleted in that time is
    found. An older day is taken at its plan file's word.
    """
    planned = plans.days(paths)
    if not planned:
        return today
    day = planned[0]
    while day < today:
        plan = plans.read_plan(paths, day)
        if plan is None:
            return day
        recent = (today - day).days <= rules.recheck_days
        if not (is_complete(paths, plan, rules, now) if recent else plan.complete):
            return day
        day += timedelta(days=1)
    return today


def job_for(paths: Paths, pull: PlannedPull) -> Job:
    """The job that carries out a planned pull."""
    if pull.collector == schedule.COLLECTOR:
        job = schedule.job(paths)
    elif pull.collector == games.COLLECTOR:
        job = games.job_for_pull(pull)
    else:
        raise CollectorError(
            f'The plan names a collector called "{pull.collector}", which swish doesn\'t have.'
        )
    filed = replace(job.pull, pull_id=pull.pull_id, slot_at=pull.slot_at, reason=pull.reason)
    return replace(job, pull=filed)


def attempt_of(outcome: Outcome, pull_id: int, at: datetime) -> Attempt | None:
    """The line an outcome adds to the attempts file. A job that was never tried adds none."""
    if outcome.result is Result.STOPPED or outcome.tries < 1:
        return None
    companion = outcome.companion
    return Attempt(
        pull_id=pull_id,
        at=at,
        result=outcome.result.value,
        detail=outcome.detail,
        path=companion.path if companion is not None else None,
        file_id=companion.file_id if companion is not None else None,
        tries=outcome.tries,
    )
