"""The database's copy of the run log is loaded from the lanes' files, and a rebuilt one matches."""

import errno
import io
import os
from pathlib import Path
from typing import Any

import pytest

from swish.common import Lane, Runtime
from swish.db import migrate, visit
from swish.scheduler import job_runs, lanes, queries, run_log
from tests.helpers import FakeClock
from tests.scheduler.helpers import (
    CHAIN,
    COMMIT,
    DAY,
    Commands,
    eastern,
    jobs_of,
    minute,
    runs,
    runtime_with,
)


def rows(runtime: Runtime) -> list[tuple[Any, ...]]:
    with visit(runtime.paths) as db:
        return db.execute(queries.JOB_RUNS).fetchall()


# The chain with no second tries, so a step that fails is given up at once.
ONE_TRY = jobs_of(CHAIN.model_dump()["jobs"], retry_after_seconds=[])


@pytest.fixture
def runtime(home: Path) -> Runtime:
    runtime = runtime_with(home, ONE_TRY)
    migrate(runtime.paths)
    return runtime


def a_morning(runtime: Runtime, fails: str | None = None) -> FakeClock:
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    commands.takes = {"collect": 75.0}
    if fails:
        commands.ends[fails] = 1
    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    return clock


def test_every_run_gets_a_row(runtime: Runtime) -> None:
    a_morning(runtime, fails="parse")

    assert job_runs.load(runtime.paths) == 6
    loaded = rows(runtime)
    assert [(row[0], row[1], row[9]) for row in loaded] == [
        (1, "morning_chain.collect", "success"),
        (2, "morning_chain.buy_back", "success"),
        (3, "morning_chain.parse", "failed"),
        (4, "morning_chain.score", "skipped"),
        (5, "morning_chain.audit", "skipped"),
        (6, "morning_chain.back_up", "success"),
    ]
    log = f"logs/{DAY.isoformat()}/morning_chain.collect-1.log"
    assert loaded[0] == (
        *(1, "morning_chain.collect", "bulk", DAY.isoformat(), eastern(6, 0), 1, "schedule"),
        *(eastern(6, 0), eastern(6, 1, 15), "success", None, None, COMMIT, log),
    )
    assert (runtime.paths.data / log).is_file()
    assert loaded[3][11] == "It waits for morning_chain.parse, which did not succeed."
    assert loaded[3][13] is None


def test_a_load_reads_only_the_files_that_have_grown(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    migrate(runtime.paths)
    clock = a_morning(runtime, fails="parse")
    assert job_runs.load(runtime.paths) == 4
    assert job_runs.load(runtime.paths) == 0

    # Five minutes on the failed step is tried again and the chain finishes. The rows follow.
    clock.advance(300)
    lanes.run_lane(runtime, clock, "bulk", runner=Commands(clock))
    assert job_runs.load(runtime.paths) == 7
    assert [(row[1], row[9], row[5]) for row in rows(runtime)] == [
        ("morning_chain.collect", "success", 1),
        ("morning_chain.buy_back", "success", 1),
        ("morning_chain.parse", "failed", 1),
        ("morning_chain.back_up", "success", 1),
        ("morning_chain.parse", "success", 2),
        ("morning_chain.score", "success", 1),
        ("morning_chain.audit", "success", 1),
    ]


def test_a_run_still_going_is_loaded_as_running_and_brought_up_to_date_when_it_ends(runtime: Runtime) -> None:
    started = run_log.start(
        runtime.paths,
        job_name="morning_chain.collect",
        lane="bulk",
        target=DAY,
        due_at=eastern(6, 0),
        attempt=1,
        trigger="schedule",
        started_at=eastern(6, 0),
        code_commit=COMMIT,
    )
    job_runs.load(runtime.paths)
    assert [(row[8], row[9]) for row in rows(runtime)] == [(None, "running")]

    run_log.finish(started, finished_at=eastern(6, 9), status="partial", rows_written=140, message="1 held")
    job_runs.load(runtime.paths)
    assert [(row[8], row[9], row[10], row[11]) for row in rows(runtime)] == [
        (eastern(6, 9), "partial", 140, "1 held")
    ]


def test_an_emptied_table_is_rebuilt_from_the_files_and_matches(runtime: Runtime) -> None:
    a_morning(runtime, fails="score")
    job_runs.load(runtime.paths)
    before = rows(runtime)
    with visit(runtime.paths) as db:
        db.execute("DELETE FROM ops.job_runs")

    assert job_runs.load(runtime.paths) == 0
    assert job_runs.load(runtime.paths, everything=True) == len(before)
    assert rows(runtime) == before


def test_half_a_line_left_by_a_power_cut_is_passed_over_and_stops_nothing(runtime: Runtime) -> None:
    clock = a_morning(runtime)
    (file,) = run_log.files(runtime.paths)
    with file.open("a") as handle:
        handle.write('{"kind": "start", "run_id": 7, "job_na')

    # The next lines are written on lines of their own, and every reader carries on.
    clock.time = eastern(11, 0)
    by_hand = lanes.run_by_hand(runtime, clock, "morning_chain.audit", runner=Commands(clock))
    unreadable: list[str] = []
    read = run_log.read(runtime.paths, unreadable=unreadable)

    assert [run.run_id for run in read] == [1, 2, 3, 4, 5, 6, by_hand.run_id]
    assert unreadable == [f"{file}, line 13"]
    assert job_runs.load(runtime.paths) == 7


def test_a_file_with_only_lines_that_cannot_be_read_is_read_once(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = runtime.paths.job_runs_file(DAY, "bulk")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('{"kind": "start", "run_id": 7, "job_na\n')
    assert job_runs.load(runtime.paths) == 0

    monkeypatch.setattr(run_log, "read_file", lambda _: pytest.fail("It hasn't grown since the last load."))
    assert job_runs.load(runtime.paths) == 0


def test_a_line_the_drive_takes_in_parts_is_written_whole(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write to a drive that is nearly full may take only the first part of a line."""
    write = os.write
    monkeypatch.setattr(os, "write", lambda handle, text: write(handle, text[:20]))
    a_morning(runtime)
    unreadable: list[str] = []
    assert len(run_log.read(runtime.paths, unreadable=unreadable)) == 6 and unreadable == []


def test_the_first_day_is_written_whole_or_not_at_all(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Half a date would make a later day the first, and the days before it would never be caught up."""
    paths = runtime_with(home, ONE_TRY).paths

    def stopped(*_: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", stopped)
        with pytest.raises(OSError, match="No space left"):
            run_log.first_day(paths, DAY)
    assert not paths.job_runs_first_day_file.exists()
    assert run_log.first_day(paths, DAY) == DAY
    assert run_log.first_day(paths, eastern(6, 0, day=DAY).date()) == DAY


def test_a_jobs_command_runs_inside_the_lane_through_the_swish_command(runtime: Runtime) -> None:
    a_morning(runtime)
    log = io.StringIO()

    assert lanes.run_in_process(runtime, ["load-run-log"], log) == 0
    assert log.getvalue() == "6 runs written to ops.job_runs.\n"
    assert len(rows(runtime)) == 6

    # A command that fails says why in the job's log, and the lane carries on.
    assert lanes.run_in_process(runtime, ["no-such-command"], log) == 2
    assert "No such command 'no-such-command'" in log.getvalue()
    assert lanes.run_in_process(runtime, ["run", "no_such_job"], log) == 1
    assert "There is no job called no_such_job" in log.getvalue()


def test_the_real_lane_runs_the_real_job_that_loads_the_log(runtime: Runtime) -> None:
    a_morning(runtime)
    jobs = jobs_of({"load_run_log": minute("react", "load-run-log")})
    real = Runtime(
        paths=runtime.paths,
        checkout=runtime.checkout,
        settings=runtime.settings.model_copy(update={"jobs": jobs}),
    )

    report = lanes.run_lane(real, FakeClock(eastern(6, 5)), "react")

    assert (report.state, report.runs) == ("worked", [])
    assert len(rows(real)) == 6
    # The load says nothing about itself, so it leaves no line and never loads its own run.
    assert len(runs(real)) == 6


def started(runtime: Runtime, name: str, minutes: int, lane: Lane = "bulk") -> run_log.Run:
    return run_log.start(
        runtime.paths,
        job_name=name,
        lane=lane,
        target=DAY,
        due_at=eastern(6, 0),
        attempt=1,
        trigger="schedule",
        started_at=eastern(6, minutes),
        code_commit=COMMIT,
        with_log=False,
    )


def test_a_run_id_is_not_used_before_the_counter_has_moved_on(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert started(runtime, "morning_chain.collect", 0).run_id == 1

    def full(*_: object) -> Path:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", full)
        with pytest.raises(OSError, match="space"):
            started(runtime, "morning_chain.parse", 1)
    # The counter is whole and nothing says that a second run began.
    assert runtime.paths.job_runs_id_file.read_text() == "2\n"
    assert [run.run_id for run in run_log.read(runtime.paths)] == [1]
    assert started(runtime, "morning_chain.parse", 2).run_id == 2


def test_two_runs_with_one_id_do_not_stop_the_log_from_loading(
    runtime: Runtime, caplog: pytest.LogCaptureFixture
) -> None:
    for name, minutes in (("morning_chain.collect", 0), ("morning_chain.parse", 1)):
        run_log.finish(started(runtime, name, minutes), finished_at=eastern(6, minutes, 30), status="success")
    # The Mac lost its power before the counter reached the drive, and another lane is given an ID again.
    runtime.paths.job_runs_id_file.write_text("2\n")
    run_log.finish(
        started(runtime, "morning_message", 2, "react"),
        finished_at=eastern(6, 3),
        status="failed",
        message="No.",
    )

    assert job_runs.load(runtime.paths) == 2
    assert [(row[0], row[1], row[9]) for row in rows(runtime)] == [
        (1, "morning_chain.collect", "success"),
        (2, "morning_message", "failed"),
    ]
    assert "Two runs in the run log have the ID 2. The later one is kept." in caplog.text
