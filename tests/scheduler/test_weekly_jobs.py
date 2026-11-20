"""A weekly job: a daily job that is due on one day of the week."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from swish.common import Runtime
from swish.scheduler import lanes
from tests.helpers import FakeClock
from tests.scheduler.helpers import Commands, daily, eastern, jobs_of, runs, runtime_with, told

SUNDAY, MONDAY, TUESDAY = date(2026, 11, 15), date(2026, 11, 16), date(2026, 11, 17)
JOBS = jobs_of(
    {
        "morning_chain.collect": daily("bulk", "06:00", "collect", "{date}"),
        "monday_chain.export": {
            **daily("bulk", "06:00", "export", "{date}", waits_for=["morning_chain.collect"]),
            "on": "monday",
        },
        "monday_chain.tidy": {
            **daily("bulk", "06:00", "tidy", waits_for=["monday_chain.export"]),
            "on": "monday",
        },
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


def test_a_weekly_job_runs_on_its_day_after_what_it_waits_for_and_not_again_that_week(
    runtime: Runtime,
) -> None:
    commands = Commands(FakeClock())
    assert start(runtime, commands, SUNDAY, 6) == ["collect 2026-11-15"]
    assert start(runtime, commands, MONDAY, 5, 59) == []

    assert start(runtime, commands, MONDAY, 6) == ["collect 2026-11-16", "export 2026-11-16", "tidy"]

    assert start(runtime, commands, MONDAY, 6, 1) == []
    for day in range(17, 23):
        assert start(runtime, commands, date(2026, 11, day), 6) == [f"collect 2026-11-{day}"]
    assert start(runtime, commands, date(2026, 11, 23), 6) == [
        "collect 2026-11-23",
        "export 2026-11-23",
        "tidy",
    ]


def test_after_a_monday_asleep_it_runs_on_the_next_morning_awake_once(runtime: Runtime) -> None:
    commands = Commands(FakeClock())
    start(runtime, commands, SUNDAY, 6)

    # The lid is closed all Monday, and for two weeks after that.
    late = date(2026, 12, 2)
    ran = start(runtime, commands, late, 9, 30)

    # Every missed morning in the last week gets its collect step. The weekly jobs run once, for the
    # last Monday, and not for the Mondays before it.
    assert [text for text in ran if not text.startswith("collect")] == ["export 2026-11-30", "tidy"]
    assert ran.index("export 2026-11-30") > ran.index("collect 2026-11-30")
    weekly = [told(run) for run in runs(runtime) if run.job_name.startswith("monday_chain")]
    assert weekly == [
        ("monday_chain.export", "2026-11-30", "success", 1, "catch_up"),
        ("monday_chain.tidy", "2026-11-30", "success", 1, "catch_up"),
    ]
    assert start(runtime, commands, late + timedelta(days=1), 6) == ["collect 2026-12-03"]


def test_a_weekly_job_that_gave_up_on_monday_gets_fresh_tries_on_tuesday(runtime: Runtime) -> None:
    commands = Commands(FakeClock())
    start(runtime, commands, SUNDAY, 6)
    commands.ends["export"] = 1
    for minutes in range(0, 90):
        start(runtime, commands, MONDAY, 6 + minutes // 60, minutes % 60)
    assert len(commands.of("export")) == 4
    assert commands.of("tidy") == []
    assert start(runtime, commands, MONDAY, 12) == []

    commands.ends["export"] = 0
    # The oldest day comes first, so Monday's jobs run ahead of Tuesday's.
    assert start(runtime, commands, TUESDAY, 6) == ["export 2026-11-16", "tidy", "collect 2026-11-17"]
    tried = [told(run) for run in runs(runtime) if run.job_name == "monday_chain.export"]
    assert tried[-1] == ("monday_chain.export", "2026-11-16", "success", 5, "retry")
    assert start(runtime, commands, TUESDAY, 6, 1) == []


def test_run_by_hand_starts_a_weekly_job_for_the_last_time_its_day_came(runtime: Runtime) -> None:
    commands = Commands(FakeClock(eastern(15, 0, day=date(2026, 11, 19))))
    start(runtime, commands, date(2026, 11, 19), 6)

    run = lanes.run_by_hand(runtime, commands.clock, "monday_chain.export", runner=commands)

    assert told(run) == ("monday_chain.export", "2026-11-16", "success", 1, "manual")


def test_a_weekly_job_is_not_due_for_a_monday_before_the_lanes_first_ran_here(runtime: Runtime) -> None:
    commands = Commands(FakeClock())
    # The lanes start for the first time on a Thursday. The Monday before is not owed.
    assert start(runtime, commands, date(2026, 11, 19), 6) == ["collect 2026-11-19"]
    assert start(runtime, commands, date(2026, 11, 22), 6) == [
        "collect 2026-11-20",
        "collect 2026-11-21",
        "collect 2026-11-22",
    ]
    assert start(runtime, commands, date(2026, 11, 23), 6)[-2:] == ["export 2026-11-23", "tidy"]


def test_a_job_that_runs_every_day_cannot_wait_for_a_weekly_one() -> None:
    with pytest.raises(ValidationError, match="b waits for a, which runs only on mondays"):
        jobs_of(
            {
                "a": {**daily("bulk", "06:00", "a"), "on": "monday"},
                "b": daily("bulk", "06:00", "b", waits_for=["a"]),
            }
        )
    with pytest.raises(ValidationError, match="Input should be 'monday', 'tuesday'"):
        jobs_of({"a": {**daily("bulk", "06:00", "a"), "on": "mon"}})
