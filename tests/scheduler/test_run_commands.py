"""The run queue's two commands as the lanes run them, and the queue as `swish status` shows it."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Runtime
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import lanes, run_log, status
from tests.helpers import FakeClock
from tests.scheduler.run_helpers import EARLY, LATE, at, game_day, requests


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock(at(9, 59))
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    return clock


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return game_day(home)


def swish(runtime: Runtime, *command: str) -> tuple[int, list[str]]:
    result = CliRunner().invoke(app, list(command), obj=runtime)
    return result.exit_code, result.output.splitlines()


def test_request_runs_says_what_it_asked_for(runtime: Runtime, clock: FakeClock) -> None:
    assert swish(runtime, "request-runs") == (0, ["Nothing to ask for."])
    clock.time = at(10)
    assert swish(runtime, "request-runs") == (
        0,
        [
            f"Asked for the morning run of game {EARLY}.",
            f"Asked for the morning run of game {LATE}.",
            "2 scored runs asked for",
        ],
    )
    # The laptop sleeps until 5:20 PM: the afternoon runs are asked for too late, and say so.
    clock.time = at(17, 20)
    code, lines = swish(runtime, "request-runs")
    assert code == 0 and lines[-1] == "4 scored runs missed"
    assert f"Missed the afternoon run of game {LATE}: it wasn't started in time." in lines


def test_run_projections_closes_a_request_it_cant_run_and_ends_partial(
    runtime: Runtime, clock: FakeClock
) -> None:
    assert swish(runtime, "run-projections") == (0, ["Nothing was waiting."])
    clock.time = at(10)
    swish(runtime, "request-runs")

    # The games are on the schedule and no season before them is loaded, so there are no league
    # rates to run them with.
    report = lanes.run_lane(runtime, clock, "run")

    (run,) = report.runs
    assert (run.job_name, run.status, run.message, run.rows_written) == (
        "projection_runs",
        "partial",
        "2 failed",
        0,
    )
    assert requests(runtime.paths) == [(EARLY, "morning", "failed"), (LATE, "morning", "failed")]
    log = lanes.log_file(runtime.paths, run)
    assert (
        log is not None
        and f"The morning run of game {EARLY}: The league's rates of 2025 couldn't be read:"
        in log.read_text()
    )
    # A minute with nothing waiting writes no run down.
    clock.advance(60)
    assert lanes.run_lane(runtime, clock, "run").runs == []


def test_the_react_lane_writes_a_minute_down_only_when_it_asked_for_something(
    runtime: Runtime, clock: FakeClock
) -> None:
    assert lanes.run_lane(runtime, clock, "react").runs == []
    clock.time = at(10)
    (run,) = lanes.run_lane(runtime, clock, "react").runs
    assert (run.job_name, run.status, run.message, run.rows_written) == (
        "request_runs",
        "success",
        "2 scored runs asked for",
        2,
    )
    assert [one.job_name for one in run_log.read(runtime.paths)] == ["request_runs"]


def test_status_shows_the_queue(runtime: Runtime, clock: FakeClock) -> None:
    assert not any(line.startswith("Run queue") for line in status.lines(runtime, at(9, 59)))
    clock.time = at(10)
    swish(runtime, "request-runs")
    shown = status.lines(runtime, at(10, 2))
    start = shown.index("Run queue, as of 2 minutes ago")
    assert shown[start : start + 4] == [
        "Run queue, as of 2 minutes ago",
        f"  waiting  the morning run of game {EARLY}, due 10:00",
        f"  waiting  the morning run of game {LATE}, due 10:00",
        "",
    ]

    swish(runtime, "run-projections")
    shown = status.lines(runtime, at(10, 3))
    start = shown.index("Run queue, as of 3 minutes ago")
    assert shown[start + 1 : start + 3] == ["  nothing waiting", "  Today: 2 failed."]
    assert shown[start + 3].startswith(
        f"  failed   the morning run of game {EARLY}: The league's rates of 2025 couldn't be read:"
    )
