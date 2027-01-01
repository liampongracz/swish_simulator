"""Holding the laptop awake: after the morning wake, on a game day until the last timed pull, and until the
daily jobs that need it have had their turn."""

import os
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.collectors import cli as collectors_cli
from swish.collectors import plans
from swish.common import Runtime, start
from swish.scheduler import awake, lanes, run_log
from swish.scheduler import cli as scheduler_cli
from tests.collectors.helpers import SavedResponses, eastern, two_games_a_day
from tests.helpers import FakeClock
from tests.scheduler.helpers import Commands, daily, jobs_of, minute, runtime_with
from tests.scheduler.helpers import eastern as scheduler_time

FRIDAY = date(2026, 11, 13)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """Friday 13 November at 6:05 AM Eastern. The laptop's own clock is on UTC in a test."""
    clock = FakeClock(eastern(13, 6, 5))
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(collectors_cli, "new_clock", lambda: clock)
    return clock


@pytest.fixture
def game_day(home: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> Runtime:
    """A home whose plan for Friday has two games that tip off at 7 PM Eastern."""
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    monkeypatch.setattr(collectors_cli, "new_transport", lambda: responses)
    for command in (["doctor"], ["db", "migrate"], ["collect", "daily"]):
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 0, result.output
    return start()


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A stand-in for the caffeinate tool, which notes how it was started."""
    commands: list[list[str]] = []

    monkeypatch.setattr(awake, "tool", lambda: "/usr/bin/caffeinate")
    monkeypatch.setattr(awake, "_start", commands.append)
    monkeypatch.setattr(awake, "_held_while_running", False)
    return commands


def without_daily_jobs(runtime: Runtime) -> Runtime:
    """The same runtime with none of the jobs file's daily jobs, which hold the laptop on their own."""
    jobs = jobs_of({"pulls": minute("fetch", "pulls")})
    return replace(runtime, settings=runtime.settings.model_copy(update={"jobs": jobs}))


def test_the_laptop_is_held_for_a_while_after_its_morning_wake(home: Path) -> None:
    CliRunner().invoke(app, ["doctor"])
    runtime = without_daily_jobs(start())

    def at(hour: int, minute: int) -> str | None:
        return awake.reason_to_hold(runtime, datetime(2026, 11, 16, hour, minute, tzinfo=UTC))

    # It wakes at 5:55 and is held for 20 minutes. This day has no plan, so nothing else holds it.
    assert at(5, 54) is None
    assert at(5, 55) == "it woke at 05:55 for the morning's work"
    assert at(6, 14) == "it woke at 05:55 for the morning's work"
    assert at(6, 15) is None
    assert at(19, 0) is None


def test_on_a_game_day_it_is_held_until_just_after_the_last_timed_pull(game_day: Runtime) -> None:
    game_day = without_daily_jobs(game_day)
    plan = plans.read_plan(game_day.paths, FRIDAY)
    assert plan is not None
    # The last poll of the lineups file runs out five minutes after the 7 PM tips.
    last = max(pull.expires_at for pull in plan.pulls if pull.timed and pull.expires_at)
    assert last == eastern(13, 19, 5)

    reason = "today has games, and the last timed pull runs out at 00:15"
    assert awake.reason_to_hold(game_day, eastern(13, 6, 5)) == reason
    assert awake.reason_to_hold(game_day, eastern(13, 15, 30)) == reason
    assert awake.reason_to_hold(game_day, eastern(13, 19, 14)) == reason
    assert awake.reason_to_hold(game_day, eastern(13, 19, 15)) is None
    # The injury reports go on all night, and they alone keep nothing awake.
    assert awake.reason_to_hold(game_day, eastern(13, 23, 0)) is None


def test_a_day_whose_plan_has_no_games_holds_nothing(game_day: Runtime, clock: FakeClock) -> None:
    clock.time = eastern(16, 9, 0)
    assert CliRunner().invoke(app, ["collect", "daily"]).exit_code == 0
    plan = plans.read_plan(game_day.paths, date(2026, 11, 16))
    assert plan is not None and any(pull.timed for pull in plan.pulls)
    game_day = without_daily_jobs(game_day)

    assert awake.reason_to_hold(game_day, eastern(16, 9, 0)) is None
    assert awake.reason_to_hold(game_day, eastern(16, 19, 0)) is None


def test_it_is_held_until_a_job_that_failed_has_been_tried_again(
    home: Path, started: list[list[str]]
) -> None:
    """At 6 AM the Wi-Fi may not be back yet. With no plan made there is no game day to stay awake for, and a
    laptop that slept before the next try would miss the day's games."""
    runtime = runtime_with(home, jobs_of({"collect": daily("bulk", "06:00", "collect")}))
    clock = FakeClock(scheduler_time(6, 0))
    commands = Commands(clock)
    commands.ends["collect"] = 1

    reasons = {}
    for minutes in range(83):
        clock.time = scheduler_time(6, 0) + timedelta(minutes=minutes)
        # The fetch lane asks before the bulk lane has started its job.
        reasons[minutes] = awake.reason_to_hold(runtime, clock.now())
        lanes.run_lane(runtime, clock, "bulk", runner=commands)

    # It fails at 6:00 and at each of its three retries, and is then left until the next morning. The
    # laptop's clock is on UTC in a test.
    assert len(commands.texts) == 4
    said = list(dict.fromkeys(reasons.values()))
    assert said == [
        "collect is due",
        "collect is tried again at 11:05",
        "collect is tried again at 11:20",
        "collect is tried again at 12:20",
        None,
    ]
    assert min(minutes for minutes, reason in reasons.items() if reason is None) == 81


def test_it_is_held_every_day_until_the_jobs_it_is_told_to_stay_for_are_done(home: Path) -> None:
    jobs = jobs_of(
        {
            "message": daily("react", "07:30", "message"),
            "afternoon": {**daily("bulk", "13:00", "afternoon"), "catch_up": False},
            "evening": daily("bulk", "21:00", "evening"),
        }
    )
    told = jobs.laptop.model_copy(update={"wake_at": "10:55", "awake_for": ["message", "afternoon"]})
    runtime = runtime_with(home, jobs.model_copy(update={"laptop": told}))
    clock = FakeClock(scheduler_time(6, 30))

    def held() -> str | None:
        return awake.reason_to_hold(runtime, clock.now())

    # A day without games, half an hour after the 5:55 AM wake, which is 10:55 on the test's clock. The
    # lanes began the day before.
    run_log.first_day(runtime.paths, scheduler_time(6, 0).date())
    assert held() == "message is due at 12:30"
    clock.time = scheduler_time(7, 30)
    assert held() == "message is due"
    lanes.run_lane(runtime, clock, "react", runner=Commands(clock))
    clock.advance(60)
    assert held() == "afternoon is due at 18:00"
    # A lane that is paused starts nothing, so nothing is waited for.
    lanes.pause(runtime.paths, "bulk", clock.now())
    assert held() is None
    lanes.resume(runtime.paths, "bulk")
    clock.time = scheduler_time(13, 0)
    lanes.run_lane(runtime, clock, "bulk", runner=Commands(clock))
    clock.advance(60)
    # The evening's job isn't one it stays awake for, and nor is tomorrow's message before the wake.
    assert held() is None
    clock.time = scheduler_time(21, 0)
    lanes.run_lane(runtime, clock, "bulk", runner=Commands(clock))
    clock.time = scheduler_time(5, 30, day=clock.now().date() + timedelta(days=1))
    assert held() is None


def test_a_laptop_west_of_eastern_is_not_held_through_the_night(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In Los Angeles the next Eastern day begins at 9 PM, when this morning's wake is long past."""
    jobs = jobs_of(
        {
            "message": daily("react", "07:30", "message"),
            "afternoon": {**daily("bulk", "13:00", "afternoon"), "catch_up": False},
        }
    )
    told = jobs.laptop.model_copy(update={"wake_at": "05:55", "awake_for": ["message", "afternoon"]})
    runtime = runtime_with(home, jobs.model_copy(update={"laptop": told}))
    today = scheduler_time(0, 0).date()
    run_log.first_day(runtime.paths, today)

    with monkeypatch.context() as patched:
        patched.setenv("TZ", "America/Los_Angeles")
        time.tzset()
        try:
            reasons = {
                at: awake.reason_to_hold(runtime, scheduler_time(*at, day=today))
                # From 9:00 PM the evening before to 10:00 AM, where the laptop is.
                for at in ((0, 0), (3, 0), (7, 29), (7, 30), (8, 55), (12, 59))
            }
            clock = FakeClock(scheduler_time(9, 15, day=today))
            lanes.run_lane(runtime, clock, "react", runner=Commands(clock))
            after = awake.reason_to_hold(runtime, clock.now())
        finally:
            patched.undo()
            time.tzset()

    assert list(reasons.values()) == [
        None,
        None,
        None,
        "message is due",
        "it woke at 05:55 for the morning's work",
        "message is due",
    ]
    assert after == "afternoon is due at 10:00"


def test_the_repositorys_jobs_file_stays_awake_for_the_message_and_the_afternoons_run(home: Path) -> None:
    CliRunner().invoke(app, ["doctor"])
    jobs = start().settings.jobs
    assert jobs.laptop.awake_for == ["morning_message", "afternoon_collect"]
    assert [jobs.jobs[name].at for name in jobs.laptop.awake_for] == ["07:30", "13:00"]


def test_holding_asks_caffeinate_for_a_little_over_two_minutes(started: list[list[str]]) -> None:
    assert awake.hold()
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-t", "150"]]


def test_a_lane_that_works_holds_the_laptop_for_as_long_as_it_lives(started: list[list[str]]) -> None:
    assert awake.hold_while_running()
    assert not awake.hold_while_running()
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-w", str(os.getpid())]]


def test_a_computer_without_caffeinate_holds_nothing() -> None:
    assert not awake.hold()
    assert not awake.hold_while_running()


def test_the_keep_awake_command_says_what_it_did(
    game_day: Runtime, clock: FakeClock, started: list[list[str]]
) -> None:
    game_day = without_daily_jobs(game_day)
    held = CliRunner().invoke(app, ["keep-awake"], obj=game_day)
    assert held.exit_code == 0
    assert held.output == (
        "Holding the laptop awake, because today has games, and the last timed pull runs out at 00:15.\n"
    )
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-t", "150"]]

    clock.time = eastern(13, 19, 15) + timedelta(seconds=1)
    free = CliRunner().invoke(app, ["keep-awake"], obj=game_day)
    assert free.output == "The laptop is free to sleep: there is nothing to stay awake for.\n"
    assert len(started) == 1


def test_the_keep_awake_command_says_so_on_a_computer_without_caffeinate(game_day: Runtime) -> None:
    output = CliRunner().invoke(app, ["keep-awake"]).output
    assert output.startswith("The laptop should stay awake, because today has games")
    assert output.endswith("This computer has no caffeinate.\n")


def test_a_lane_holds_the_laptop_for_a_daily_job_and_not_for_one_due_every_minute(
    home: Path, started: list[list[str]]
) -> None:
    jobs = jobs_of({"pulls": minute("fetch", "pulls"), "chain": daily("fetch", "06:00", "chain")})
    runtime = runtime_with(home, jobs)
    clock = FakeClock(scheduler_time(5, 59))
    commands = Commands(clock)

    lanes.run_lane(runtime, clock, "fetch", runner=commands)
    assert commands.texts == ["pulls"] and started == []

    clock.time = scheduler_time(6, 0)
    lanes.run_lane(runtime, clock, "fetch", runner=commands)
    assert commands.texts == ["pulls", "pulls", "chain"]
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-w", str(os.getpid())]]
