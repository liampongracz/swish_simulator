"""Holding the laptop awake: after the morning wake, and on a game day until the last timed pull."""

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.collectors import cli as collectors_cli
from swish.collectors import plans
from swish.common import Runtime, start
from swish.scheduler import awake, lanes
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


def test_the_laptop_is_held_for_a_while_after_its_morning_wake(home: Path) -> None:
    CliRunner().invoke(app, ["doctor"])
    runtime = start()

    def at(hour: int, minute: int) -> str | None:
        return awake.reason_to_hold(runtime, datetime(2026, 11, 16, hour, minute, tzinfo=UTC))

    # It wakes at 5:55 and is held for 20 minutes. This day has no plan, so nothing else holds it.
    assert at(5, 54) is None
    assert at(5, 55) == "it woke at 05:55 for the morning's work"
    assert at(6, 14) == "it woke at 05:55 for the morning's work"
    assert at(6, 15) is None
    assert at(19, 0) is None


def test_on_a_game_day_it_is_held_until_just_after_the_last_timed_pull(game_day: Runtime) -> None:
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

    assert awake.reason_to_hold(game_day, eastern(16, 9, 0)) is None
    assert awake.reason_to_hold(game_day, eastern(16, 19, 0)) is None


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
    held = CliRunner().invoke(app, ["keep-awake"])
    assert held.exit_code == 0
    assert held.output == (
        "Holding the laptop awake, because today has games, and the last timed pull runs out at 00:15.\n"
    )
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-t", "150"]]

    clock.time = eastern(13, 19, 15) + timedelta(seconds=1)
    free = CliRunner().invoke(app, ["keep-awake"])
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
