"""A daily job that doesn't catch up: it is due for today only, and a day the laptop slept through is
not made up. The afternoon rerun of the collectors' daily run is one."""

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from swish.common import Runtime
from swish.scheduler import lanes
from tests.helpers import FakeClock
from tests.scheduler.helpers import Commands, daily, eastern, jobs_of, minute, runs, runtime_with, told

MONDAY, TUESDAY, FRIDAY = date(2026, 11, 16), date(2026, 11, 17), date(2026, 11, 20)
JOBS = jobs_of(
    {
        "morning_chain.collect": daily("bulk", "06:00", "collect", "{date}"),
        "afternoon_collect": {**daily("bulk", "13:00", "again", "{date}"), "catch_up": False},
    }
)


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return runtime_with(home, JOBS)


def start(runtime: Runtime, commands: Commands, day: date, hour: int, minute: int = 0) -> list[str]:
    """One start of the bulk lane. Returns the commands it ran."""
    before = len(commands.started)
    commands.clock.time = eastern(hour, minute, 2, day=day)
    lanes.run_lane(runtime, commands.clock, "bulk", runner=commands)
    return commands.texts[before:]


def test_it_runs_once_a_day_from_its_time(runtime: Runtime) -> None:
    commands = Commands(FakeClock())
    assert start(runtime, commands, MONDAY, 6) == ["collect 2026-11-16"]
    assert start(runtime, commands, MONDAY, 12, 59) == []

    assert start(runtime, commands, MONDAY, 13) == ["again 2026-11-16"]

    assert start(runtime, commands, MONDAY, 13, 1) == []
    assert start(runtime, commands, TUESDAY, 6) == ["collect 2026-11-17"]
    assert start(runtime, commands, TUESDAY, 13) == ["again 2026-11-17"]


def test_after_days_asleep_only_the_jobs_that_catch_up_are_run_for_the_missed_days(
    runtime: Runtime,
) -> None:
    commands = Commands(FakeClock())
    start(runtime, commands, MONDAY, 6)

    # The lid is closed from Monday morning to Friday afternoon.
    ran = start(runtime, commands, FRIDAY, 15)

    # The morning run is made up for each missed day. The afternoon run is run once, for Friday.
    assert ran == [
        "collect 2026-11-17",
        "collect 2026-11-18",
        "collect 2026-11-19",
        "collect 2026-11-20",
        "again 2026-11-20",
    ]
    again = [told(run) for run in runs(runtime) if run.job_name == "afternoon_collect"]
    assert again == [("afternoon_collect", "2026-11-20", "success", 1, "schedule")]
    assert start(runtime, commands, FRIDAY, 15, 1) == []


def test_before_its_time_it_owes_nothing_for_yesterday(runtime: Runtime) -> None:
    commands = Commands(FakeClock())
    start(runtime, commands, MONDAY, 6)

    # Awake on Monday morning only, and again on Tuesday morning: Monday's afternoon run is not owed.
    assert start(runtime, commands, TUESDAY, 9) == ["collect 2026-11-17"]
    assert start(runtime, commands, TUESDAY, 12) == []


def test_only_a_daily_job_can_be_kept_from_catching_up() -> None:
    with pytest.raises(ValidationError, match="only a daily job can be kept from catching up"):
        jobs_of({"a": {**minute("react", "a"), "catch_up": False}})
