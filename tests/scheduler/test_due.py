"""When a daily job is due: on the days the clocks change, and with few days caught up."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from swish.scheduler import due
from swish.scheduler.run_log import Run
from tests.scheduler.helpers import daily, eastern, jobs_of

# The clocks go forward at 2 AM on the first and back at 2 AM on the second.
SPRING, FALL = date(2027, 3, 14), date(2026, 11, 1)
MONDAY = date(2026, 11, 16)


def ran(job_name: str, target: date, started: datetime, **changed: Any) -> Run:
    values: dict[str, Any] = {
        "run_id": 1,
        "job_name": job_name,
        "lane": "bulk",
        "target": target,
        "due_at": started,
        "attempt": 1,
        "trigger": "schedule",
        "started_at": started,
        "code_commit": None,
        "log_path": None,
        "finished_at": started + timedelta(minutes=1),
        "status": "success",
        "rows_written": None,
        "message": None,
    }
    return Run(**{**values, **changed})


@pytest.mark.parametrize(
    ("day", "at", "in_utc"),
    [
        (SPRING - timedelta(days=1), "06:00", (11, 0)),
        (SPRING, "06:00", (10, 0)),
        # There is no 2:30 that night. The job is due as long after midnight as on any other, at 3:30.
        (SPRING, "02:30", (7, 30)),
        (FALL - timedelta(days=1), "06:00", (10, 0)),
        (FALL, "06:00", (11, 0)),
        # There are two 1:30s that night. The job is due at the first.
        (FALL, "01:30", (5, 30)),
    ],
)
def test_a_job_is_due_once_at_its_eastern_time_whatever_the_clocks_do(
    day: date, at: str, in_utc: tuple[int, int]
) -> None:
    jobs = jobs_of({"job": daily("bulk", at, "job")})
    due_at = datetime(day.year, day.month, day.day, *in_utc, tzinfo=UTC)

    def next_at(now: datetime, *runs: Run) -> due.Step | None:
        return due.next_step(jobs, "bulk", list(runs), now, first_day=day)

    assert next_at(due_at - timedelta(minutes=1)) is None
    step = next_at(due_at)
    assert step is not None and (step.target, step.trigger) == (day, "schedule")
    assert step.due_at.astimezone(UTC) == due_at
    # Done, it isn't due again when the clock shows the same time once more, or until the next day's.
    done = ran("job", day, due_at)
    for hours in range(23):
        assert next_at(due_at + timedelta(hours=hours), done) is None


@pytest.mark.parametrize("day", [SPRING, FALL])
def test_a_retry_waits_as_long_on_a_night_the_clocks_change(day: date) -> None:
    jobs = jobs_of({"job": daily("bulk", "00:30", "job")}, retry_after_seconds=[7200])
    # 1:50 AM, ten minutes before the clocks change. In the fall 1:50 comes round again an hour later.
    failed_at = eastern(1, 50, day=day).astimezone(UTC)
    failed = ran("job", day, failed_at, finished_at=failed_at, status="failed")

    def standing(minutes: int) -> str:
        steps = due.daily_steps(jobs, [failed], failed_at + timedelta(minutes=minutes), first_day=day)
        return steps[0].standing

    assert [standing(minutes) for minutes in (0, 60, 119, 120)] == ["waiting", "waiting", "waiting", "due"]


@pytest.mark.parametrize("catch_up_days", [0, 2, 5, 7])
def test_a_weekly_job_done_on_its_day_is_done_all_week_however_few_days_are_caught_up(
    catch_up_days: int,
) -> None:
    """A run log read back too few days would no longer hold Monday's run, and the job would run each day."""
    export = {**daily("bulk", "06:00", "export"), "on": "monday"}
    jobs = jobs_of({"export": export}, catch_up_days=catch_up_days)
    done = ran("export", MONDAY, eastern(6, 0, day=MONDAY))
    # The last look is a minute before the next Monday's is due.
    for hours in range(7 * 24):
        now = eastern(5, 59, day=MONDAY) + timedelta(hours=hours + 1)
        read = [done] if done.started_at.date() >= due.earliest_day(jobs, now) else []
        assert due.next_step(jobs, "bulk", read, now, first_day=MONDAY) is None, now


def test_a_weekly_job_that_waits_for_a_daily_one_needs_the_whole_week_caught_up() -> None:
    """After a Monday asleep the weekly job is due until the next one, and so must what it waits for be."""
    chain = {
        "collect": daily("bulk", "06:00", "collect"),
        "export": {**daily("bulk", "06:00", "export", waits_for=["collect"]), "on": "monday"},
    }
    with pytest.raises(ValidationError, match="catch_up_days must be 6 or more"):
        jobs_of(chain, catch_up_days=5)
    jobs = jobs_of(chain, catch_up_days=6)
    sunday = eastern(23, 0, day=MONDAY + timedelta(days=6))
    step = due.next_step(jobs, "bulk", [], sunday, first_day=MONDAY)
    assert step is not None and (step.job_name, step.target) == ("collect", MONDAY)
