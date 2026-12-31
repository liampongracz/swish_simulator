"""The lanes: a replayed day starts every job once and in order, and a job killed halfway is run again."""

import fcntl
import io
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import IO

import pytest

from swish.common import LANES, Environment, Paths, Runtime, report_run
from swish.common.paths import LIVE_COPY
from swish.scheduler import lanes, run_log
from tests.helpers import REPO_ROOT, FakeClock, make_paths
from tests.scheduler.helpers import (
    CHAIN,
    COMMIT,
    DAY,
    Commands,
    daily,
    eastern,
    jobs_of,
    minute,
    runs,
    runtime_with,
    told,
)

TOMORROW = DAY + timedelta(days=1)
CHAIN_STEPS = ["collect", "buy-back", "parse", "score", "audit", "back-up"]


class Killed(BaseException):
    """Stands in for the lane's program being killed: nothing after the job's command runs."""


def a_minute(runtime: Runtime, clock: FakeClock, commands: Commands) -> None:
    """Cron's work for one minute: a start of each of the four lanes."""
    for lane in LANES:
        lanes.run_lane(runtime, clock, lane, runner=commands)


def replay(runtime: Runtime, clock: FakeClock, commands: Commands, minutes: int) -> None:
    """Start the four lanes every minute for this long, as cron does, from the clock's time on."""
    first = clock.now()
    for number in range(minutes):
        clock.time = max(clock.time, first + timedelta(minutes=number))
        a_minute(runtime, clock, commands)


@pytest.mark.slow
def test_a_day_replayed_minute_by_minute_starts_every_job_once_and_in_order(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(0, 0))
    commands = Commands(clock)
    commands.takes = {"collect": 20.0, "parse": 400.0, "project": 180.0}

    replay(runtime, clock, commands, minutes=24 * 60)

    # The jobs due every minute started every minute, and nothing was written about them.
    assert len(commands.of("timed-pulls")) == 24 * 60
    assert len(commands.of("load-logs")) == 24 * 60
    # Each daily job started once, for the day, at its time and in the order of the jobs file.
    day = DAY.isoformat()
    others = [(at, text) for at, text in commands.started if text not in ("timed-pulls", "load-logs")]
    assert [text for _, text in others] == [
        f"collect daily {day}",
        f"buy-back {day}",
        f"parse {day}",
        f"score {day}",
        f"audit {day}",
        f"back-up {day}",
        f"project {day}",
    ]
    assert others[0][0] == eastern(6, 0)
    assert others[-1][0] == eastern(10, 0)
    assert [told(run) for run in runs(runtime)] == [
        ("morning_chain.collect", day, "success", 1, "schedule"),
        ("morning_chain.buy_back", day, "success", 1, "schedule"),
        ("morning_chain.parse", day, "success", 1, "schedule"),
        ("morning_chain.score", day, "success", 1, "schedule"),
        ("morning_chain.audit", day, "success", 1, "schedule"),
        ("morning_chain.back_up", day, "success", 1, "schedule"),
        ("morning_run", day, "success", 1, "schedule"),
    ]
    assert [run.run_id for run in runs(runtime)] == [1, 2, 3, 4, 5, 6, 7]
    assert {run.code_commit for run in runs(runtime)} == {COMMIT}


def test_a_job_killed_halfway_is_run_again(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    def killed(log: IO[str]) -> int:
        print("half of the parsing", file=log)
        raise Killed

    commands.ends["parse"] = killed
    with pytest.raises(Killed):
        lanes.run_lane(runtime, clock, "bulk", runner=commands)
    assert [told(run)[:3] for run in runs(runtime)] == [
        ("morning_chain.collect", DAY.isoformat(), "success"),
        ("morning_chain.buy_back", DAY.isoformat(), "success"),
        ("morning_chain.parse", DAY.isoformat(), "running"),
    ]

    # The next minute's start finds the run with no end, closes it and runs the job again at once.
    commands.ends.pop("parse")
    clock.advance(60)
    report = lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert commands.of("parse") == [f"parse {DAY.isoformat()}"] * 2
    parse = [run for run in runs(runtime) if run.job_name == "morning_chain.parse"]
    assert [(run.status, run.attempt, run.trigger, run.interrupted) for run in parse] == [
        ("failed", 1, "schedule", True),
        ("success", 2, "retry", False),
    ]
    assert parse[0].message == "The lane ended before the job finished."
    assert parse[0].finished_at == eastern(6, 1)
    assert report.runs[0].run_id == parse[0].run_id
    # The rest of the chain followed, and the jobs done before the kill were not run again.
    assert [text.split()[0] for text in commands.texts] == [*CHAIN_STEPS[:3], *CHAIN_STEPS[2:]]
    # What the killed job had printed is still in its log file.
    file = lanes.log_file(runtime.paths, parse[0])
    assert file is not None
    assert "half of the parsing" in file.read_text()


_LANE_IN_A_PROGRAM = """
    import sys, time
    from pathlib import Path
    from swish.common import SystemClock
    from swish.scheduler import lanes
    from tests.scheduler.helpers import daily, jobs_of, runtime_with

    home, limit = Path(sys.argv[1]), int(sys.argv[2])
    jobs = jobs_of({"slow": daily("bulk", "00:00", "slow")})
    jobs.lanes["bulk"] = jobs.lanes["bulk"].model_copy(update={"time_limit_seconds": limit})

    def slow(runtime, command, log):
        print("started the slow job", file=log, flush=True)
        (home / "began").write_text("x")
        time.sleep(60)
        return 0

    lanes.run_lane(runtime_with(home, jobs), SystemClock(), "bulk", runner=slow)
"""


def start_a_lane_in_its_own_program(home: Path, limit_seconds: int) -> subprocess.Popen[bytes]:
    """Start the bulk lane, with one job that takes a minute, in a second program. Wait for the job."""
    home.mkdir(parents=True, exist_ok=True)
    program = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(_LANE_IN_A_PROGRAM), str(home), str(limit_seconds)],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    deadline = time.monotonic() + 30
    while not (home / "began").exists():
        assert program.poll() is None, "the lane ended before its job began"
        assert time.monotonic() < deadline, "the lane's job never began"
        time.sleep(0.02)
    return program


def slow_job_runtime(home: Path) -> Runtime:
    return runtime_with(home, jobs_of({"slow": daily("bulk", "00:00", "slow")}))


@pytest.mark.slow
def test_a_lane_whose_program_is_killed_frees_its_lock_and_its_job_is_run_again(home: Path) -> None:
    program = start_a_lane_in_its_own_program(home, limit_seconds=300)
    runtime = slow_job_runtime(home)
    clock = FakeClock(run_log.read(runtime.paths)[0].started_at + timedelta(seconds=30))
    commands = Commands(clock)

    # While the program lives it holds the lane's lock, so another start is turned away.
    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).state == "busy"
    assert commands.started == []

    program.send_signal(signal.SIGKILL)
    program.wait(timeout=10)
    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).state == "worked"

    assert commands.texts == ["slow"]
    assert [(run.status, run.attempt, run.interrupted) for run in runs(runtime)] == [
        ("failed", 1, True),
        ("success", 2, False),
    ]


@pytest.mark.slow
def test_a_lane_past_its_time_limit_ends_itself_and_logs_the_job_as_timed_out(home: Path) -> None:
    program = start_a_lane_in_its_own_program(home, limit_seconds=1)

    assert program.wait(timeout=20) == lanes.TIMED_OUT_CODE
    runtime = slow_job_runtime(home)
    (run,) = runs(runtime)
    assert (run.status, run.attempt) == ("timed_out", 1)
    assert run.message == "The bulk lane reached its time limit of 0.0166667 minutes."
    file = lanes.log_file(runtime.paths, run)
    assert file is not None
    assert "started the slow job" in file.read_text()

    # The work is left for the next start, which doesn't wait before it tries again.
    clock = FakeClock(run.started_at + timedelta(seconds=61))
    commands = Commands(clock)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    assert [(run.status, run.attempt, run.trigger) for run in runs(runtime)] == [
        ("timed_out", 1, "schedule"),
        ("success", 2, "retry"),
    ]


def test_the_time_limit_writes_one_end_for_the_job_it_stops(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    ended: list[int] = []
    work = lanes.LaneWork(runtime, clock, "bulk", Commands(clock), None, ended.append)

    def out_of_time(runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
        print("working", file=log)
        clock.advance(3 * 3600)
        work.time_out()
        return 0

    work.runner = out_of_time
    assert work.work() == "out_of_time"

    assert ended == [lanes.TIMED_OUT_CODE]
    (run,) = runs(runtime)
    assert told(run) == ("morning_chain.collect", DAY.isoformat(), "timed_out", 1, "schedule")
    assert run.message == "The bulk lane reached its time limit of 180 minutes."
    assert run.finished_at == eastern(9, 0)


def stops_at_its_limit(
    runtime: Runtime,
    meanwhile: Callable[[lanes.LaneWork, pytest.MonkeyPatch], None],
    at_the_end: Callable[[], None] = lambda: None,
) -> list[int]:
    """Run the bulk lane until its time limit passes under the first job. ``meanwhile`` is what goes
    wrong while the program is being ended, and ``at_the_end`` is called once it is. Gives the codes it
    was ended with."""
    clock = FakeClock(eastern(6, 0))
    ended: list[int] = []
    work = lanes.LaneWork(runtime, clock, "bulk", Commands(clock), None, ended.append)

    def out_of_time(runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
        clock.advance(3 * 3600)
        with pytest.MonkeyPatch.context() as patched:
            meanwhile(work, patched)
            work.time_out()
        at_the_end()
        return 0

    work.runner = out_of_time
    assert work.work() == "out_of_time"
    return ended


@pytest.mark.parametrize("fault", [OSError(28, "No space left on device"), ValueError("a closed file")])
def test_the_time_limit_ends_the_program_though_the_log_cannot_be_written(
    home: Path, fault: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    """The lane would keep its lock for good, and each minute's start would call it busy."""

    def full(*_: object, **__: object) -> None:
        raise fault

    ended = stops_at_its_limit(
        runtime_with(home, CHAIN), lambda _, patched: patched.setattr(run_log, "finish", full)
    )
    assert ended == [lanes.TIMED_OUT_CODE]
    assert "The end of morning_chain.collect couldn't be logged." in caplog.text


def test_a_job_due_every_minute_that_reaches_the_time_limit_is_logged(home: Path) -> None:
    """It has no start line until it has something to say, and running out of time is that."""
    runtime = runtime_with(home, jobs_of({"load": minute("react", "load")}))
    clock = FakeClock(eastern(12, 0))
    ended: list[int] = []
    work = lanes.LaneWork(runtime, clock, "react", Commands(clock), None, ended.append)

    def out_of_time(runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
        print("half of the files", file=log)
        clock.advance(3600)
        work.time_out()
        return 0

    work.runner = out_of_time
    work.work()
    assert ended == [lanes.TIMED_OUT_CODE]
    (run,) = runs(runtime)
    assert (run.job_name, run.status) == ("load", "timed_out")
    assert "reached its time limit" in (run.message or "")
    log = lanes.log_file(runtime.paths, run)
    assert log is not None and "half of the files" in log.read_text()


def test_the_time_limit_ends_the_program_though_its_log_file_is_stuck(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    never = threading.Event()

    class Stuck(io.StringIO):
        """A log file whose lock the job's own thread holds while it waits to write."""

        def flush(self) -> None:
            never.wait(20)

    def stuck(work: lanes.LaneWork, patched: pytest.MonkeyPatch) -> None:
        patched.setattr(lanes, "LOG_TIME_OUT_WITHIN", 0.5)
        assert work.current is not None
        work.current.log = Stuck()

    began = time.monotonic()
    ended = stops_at_its_limit(runtime, stuck, never.set)

    assert ended == [lanes.TIMED_OUT_CODE] and time.monotonic() - began < 10
    # What matters was written first.
    (run,) = runs(runtime)
    assert told(run)[2] == "timed_out"


def test_the_time_limit_ends_the_program_though_the_job_is_stuck_writing_its_end(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(eastern(6, 0))
    ended: list[int] = []
    work = lanes.LaneWork(runtime_with(home, CHAIN), clock, "bulk", Commands(clock), None, ended.append)
    monkeypatch.setattr(lanes, "LOG_TIME_OUT_WITHIN", 0.05)
    with work.ending:
        work.time_out()
    assert ended == [lanes.TIMED_OUT_CODE]


def test_a_lane_that_is_working_is_left_alone(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    runtime.paths.lanes.mkdir(parents=True)

    with runtime.paths.lane_lock_file("bulk").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report = lanes.run_lane(runtime, clock, "bulk", runner=commands)
        beat = lanes.heartbeat(runtime.paths, "bulk")

    assert report.state == "busy"
    assert commands.started == []
    # It still says it was started, which is how the other lanes know cron is starting it.
    assert beat is not None
    assert (beat.at, beat.state, beat.commit) == (eastern(6, 0), "busy", COMMIT)
    # Each lane has its own lock, so the others carry on.
    assert lanes.run_lane(runtime, clock, "fetch", runner=commands).state == "worked"
    assert commands.texts == ["timed-pulls"]


def test_a_start_with_nothing_due_only_writes_its_heartbeat(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(3, 0))
    commands = Commands(clock)

    report = lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert (report.state, report.runs, commands.started) == ("worked", [], [])
    beat = lanes.heartbeat(runtime.paths, "bulk")
    assert beat is not None
    assert (beat.at, beat.state) == (eastern(3, 0), "working")
    assert run_log.files(runtime.paths) == []
    assert lanes.heartbeat(runtime.paths, "run") is None


def test_a_failed_job_is_tried_again_after_5_15_and_60_minutes_then_left_for_the_next_morning(
    home: Path,
) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    commands.ends["collect"] = 1

    replay(runtime, clock, commands, minutes=3 * 60)
    clock.time = eastern(21, 0)
    replay(runtime, clock, commands, minutes=30)

    tries = [at for at, text in commands.started if text.startswith("collect daily")]
    assert tries == [eastern(6, 0), eastern(6, 5), eastern(6, 20), eastern(7, 20)]
    collect = [run for run in runs(runtime) if run.job_name == "morning_chain.collect"]
    assert [(run.status, run.attempt, run.trigger) for run in collect] == [
        ("failed", 1, "schedule"),
        ("failed", 2, "retry"),
        ("failed", 3, "retry"),
        ("failed", 4, "retry"),
    ]
    # Nothing that waits for it started. Each such job has one line saying it was skipped.
    assert [text.split()[0] for text in commands.texts if text.split()[0] in CHAIN_STEPS] == ["collect"] * 4
    skipped = [run for run in runs(runtime) if run.status == "skipped"]
    assert [run.job_name for run in skipped] == [
        "morning_chain.buy_back",
        "morning_chain.parse",
        "morning_chain.score",
        "morning_chain.audit",
        "morning_chain.back_up",
    ]
    assert skipped[0].message == "It waits for morning_chain.collect, which did not succeed."
    assert skipped[2].message == "It waits for morning_chain.parse, which did not succeed."
    assert {run.started_at for run in skipped} == {eastern(7, 20)}
    assert all(run.log_path is None for run in skipped)

    # The next morning it gets a fresh set of tries, for the day it missed and then for the new day.
    commands.ends.pop("collect")
    commands.started.clear()
    clock.time = eastern(5, 55, day=TOMORROW)
    replay(runtime, clock, commands, minutes=10)

    assert [text for text in commands.texts if text.split()[0] in CHAIN_STEPS] == [
        *(f"{step} {DAY.isoformat()}".replace("collect ", "collect daily ") for step in CHAIN_STEPS),
        *(f"{step} {TOMORROW.isoformat()}".replace("collect ", "collect daily ") for step in CHAIN_STEPS),
    ]
    again = [run for run in runs(runtime) if run.started_at >= eastern(6, 0, day=TOMORROW)]
    assert told(again[0]) == ("morning_chain.collect", DAY.isoformat(), "success", 5, "retry")
    assert told(again[6]) == ("morning_chain.collect", TOMORROW.isoformat(), "success", 1, "schedule")


def test_a_step_made_to_fail_skips_only_the_steps_that_wait_for_it(home: Path) -> None:
    runtime = runtime_with(home, jobs_of(CHAIN.model_dump()["jobs"], retry_after_seconds=[]))
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    def breaks(log: IO[str]) -> int:
        print("Traceback (most recent call last):", file=log)
        print("ValueError: the box score doesn't add up", file=log)
        return 1

    commands.ends["parse"] = breaks
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert [(run.job_name.split(".")[1], run.status) for run in runs(runtime)] == [
        ("collect", "success"),
        ("buy_back", "success"),
        ("parse", "failed"),
        ("score", "skipped"),
        ("audit", "skipped"),
        ("back_up", "success"),
    ]
    assert runs(runtime)[2].message == "ValueError: the box score doesn't add up"
    # Another start the same day adds nothing: the skipped jobs are written down once.
    clock.advance(600)
    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).runs == []


def test_after_two_days_asleep_the_chain_covers_each_missed_day_in_order(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    commands.started.clear()

    # The lid is closed that morning and opened three mornings later, at 9:30.
    woke = DAY + timedelta(days=3)
    clock.time = eastern(9, 30, day=woke)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    days = [DAY + timedelta(days=number) for number in (1, 2, 3)]
    assert commands.texts == [
        f"{step} {day.isoformat()}".replace("collect ", "collect daily ")
        for day in days
        for step in CHAIN_STEPS
    ]
    caught_up = [run for run in runs(runtime) if run.job_name == "morning_chain.collect"][1:]
    assert [(run.target, run.trigger) for run in caught_up] == [
        (days[0], "catch_up"),
        (days[1], "catch_up"),
        (days[2], "schedule"),
    ]
    assert all(run.due_at == eastern(6, 0, day=run.target) for run in caught_up if run.target)


def test_a_new_setup_does_not_run_mornings_from_before_it_began(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(15, 0))
    commands = Commands(clock)

    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert {text.split()[-1] for text in commands.texts} == {DAY.isoformat()}
    assert runtime.paths.job_runs_first_day_file.read_text().strip() == DAY.isoformat()


def test_catch_up_goes_back_only_as_far_as_the_jobs_file_says(home: Path) -> None:
    runtime = runtime_with(home, jobs_of({"tidy": daily("bulk", "06:00", "tidy", "{date}")}, catch_up_days=2))
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    clock.time = eastern(6, 0, day=DAY + timedelta(days=30))
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert commands.texts == [
        f"tidy {(DAY + timedelta(days=number)).isoformat()}" for number in (0, 28, 29, 30)
    ]


def test_a_job_waits_for_a_job_in_another_lane(home: Path) -> None:
    jobs = jobs_of(
        {
            "collect": daily("bulk", "06:00", "collect"),
            "project": daily("run", "06:00", "project", waits_for=["collect"]),
        }
    )
    runtime = runtime_with(home, jobs)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    lanes.run_lane(runtime, clock, "run", runner=commands)
    assert commands.started == []

    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    lanes.run_lane(runtime, clock, "run", runner=commands)
    assert commands.texts == ["collect", "project"]


def test_a_paused_lane_starts_and_does_no_work_until_it_is_resumed(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    assert lanes.pause(runtime.paths, "bulk", clock.now())
    assert not lanes.pause(runtime.paths, "bulk", clock.now())
    report = lanes.run_lane(runtime, clock, "bulk", runner=commands)
    beat = lanes.heartbeat(runtime.paths, "bulk")

    assert (report.state, commands.started) == ("paused", [])
    assert beat is not None
    assert beat.state == "paused"

    assert lanes.resume(runtime.paths, "bulk")
    assert not lanes.resume(runtime.paths, "bulk")
    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).state == "worked"
    assert len(commands.started) == len(CHAIN_STEPS)


def test_a_lane_paused_while_it_works_finishes_its_job_and_starts_no_other(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    def pause_now(log: IO[str]) -> int:
        lanes.pause(runtime.paths, "bulk", clock.now())
        return 0

    commands.ends["collect"] = pause_now
    report = lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert report.state == "paused"
    assert [told(run)[:3] for run in runs(runtime)] == [("morning_chain.collect", DAY.isoformat(), "success")]


def test_a_live_lane_stops_between_jobs_when_a_deploy_holds_the_live_copy(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    live = make_paths(home, Environment.LIVE, LIVE_COPY)
    for folder in live.data_folders:
        folder.mkdir(parents=True, exist_ok=True)
    runtime = Runtime(paths=live, checkout=runtime.checkout, settings=runtime.settings)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    def hold_now(log: IO[str]) -> int:
        live.live_hold_file.write_text("A deploy began.\n")
        return 0

    commands.ends["collect"] = hold_now
    report = lanes.run_lane(runtime, clock, "bulk", runner=commands, environ={})

    assert report.state == "held"
    assert commands.texts == [f"collect daily {DAY.isoformat()}"]
    # The deploy's own commands may still run.
    live.live_hold_file.unlink()
    assert lanes.run_lane(runtime, clock, "bulk", runner=commands, environ={}).state == "worked"


def test_a_job_due_every_minute_leaves_a_line_only_when_it_has_something_to_say(home: Path) -> None:
    runtime = runtime_with(home, jobs_of({"timed_pulls": minute("fetch", "collect", "timed")}))
    clock = FakeClock(eastern(9, 0))
    commands = Commands(clock)
    commands.takes["collect"] = 4.0

    lanes.run_lane(runtime, clock, "fetch", runner=commands)
    assert runs(runtime) == []
    assert not runtime.paths.logs.exists() or list(runtime.paths.logs.rglob("*.log")) == []

    def fetched(log: IO[str]) -> int:
        print("Fetched 3 files.", file=log)
        report_run(rows=2)
        report_run(rows=1, message="3 files fetched")
        return 0

    commands.ends["collect"] = fetched
    clock.time = eastern(9, 1)
    lanes.run_lane(runtime, clock, "fetch", runner=commands)

    def failed(log: IO[str]) -> int:
        print("The injury report was not there.", file=log)
        return 1

    commands.ends["collect"] = failed
    clock.time = eastern(9, 2)
    lanes.run_lane(runtime, clock, "fetch", runner=commands)

    first, second = runs(runtime)
    assert told(first) == ("timed_pulls", None, "success", 1, "schedule")
    assert (first.rows_written, first.message) == (3, "3 files fetched")
    assert (first.started_at, first.finished_at) == (eastern(9, 1), eastern(9, 1, 4))
    assert (second.status, second.message) == ("failed", "The injury report was not there.")
    file = lanes.log_file(runtime.paths, first)
    assert file is not None
    assert file == runtime.paths.logs / DAY.isoformat() / "timed_pulls-1.log"
    assert file.read_text().startswith("swish collect timed\nJob timed_pulls, try 1, run 1, started ")
    assert file.read_text().endswith("\n\nFetched 3 files.\n")


def test_a_job_that_reports_part_of_its_work_held_back_is_partial_and_counts_as_done(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    def partly(log: IO[str]) -> int:
        report_run(rows=9, message="1 game held", partial=True)
        return 0

    commands.ends["parse"] = partly
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    parse = runs(runtime)[2]
    assert (parse.status, parse.rows_written, parse.message) == ("partial", 9, "1 game held")
    assert commands.of("score") == [f"score {DAY.isoformat()}"]
    # A report made outside a lane goes nowhere.
    report_run(rows=5)


def test_a_job_started_by_hand_runs_whatever_the_log_says_and_is_logged_as_manual(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    commands.started.clear()

    clock.time = eastern(11, 0)
    again = lanes.run_by_hand(runtime, clock, "morning_chain.parse", runner=commands)
    earlier = lanes.run_by_hand(
        runtime, clock, "morning_chain.parse", DAY - timedelta(days=4), runner=commands
    )
    quick = lanes.run_by_hand(runtime, clock, "load_logs", runner=commands)

    assert commands.texts == [
        f"parse {DAY.isoformat()}",
        f"parse {(DAY - timedelta(days=4)).isoformat()}",
        "load-logs",
    ]
    assert told(again) == ("morning_chain.parse", DAY.isoformat(), "success", 2, "manual")
    assert told(earlier) == (
        "morning_chain.parse",
        (DAY - timedelta(days=4)).isoformat(),
        "success",
        1,
        "manual",
    )
    assert told(quick) == ("load_logs", None, "success", 1, "manual")
    assert again.due_at is None

    with pytest.raises(lanes.SchedulerError, match="no job called morning"):
        lanes.run_by_hand(runtime, clock, "morning", runner=commands)
    with pytest.raises(lanes.SchedulerError, match="takes no date"):
        lanes.run_by_hand(runtime, clock, "load_logs", DAY, runner=commands)


def test_a_try_by_hand_that_fails_uses_up_none_of_the_schedulers_tries(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    commands.ends["collect"] = 1
    for _ in range(6):
        assert lanes.run_by_hand(runtime, clock, "morning_chain.collect", runner=commands).status == "failed"

    commands.ends.pop("collect")
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    collect = [run for run in runs(runtime) if run.job_name == "morning_chain.collect"]
    assert told(collect[-1]) == ("morning_chain.collect", DAY.isoformat(), "success", 7, "schedule")


def test_a_job_done_by_hand_is_not_started_again_by_its_lane(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    lanes.run_by_hand(runtime, clock, "morning_chain.collect", runner=commands)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)

    assert commands.of("collect") == [f"collect daily {DAY.isoformat()}"]
    assert len(commands.started) == len(CHAIN_STEPS)


def test_a_lane_out_of_time_starts_no_new_job(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    commands.takes["parse"] = 3 * 3600.0

    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).state == "out_of_time"
    assert [text.split()[0] for text in commands.texts] == ["collect", "buy-back", "parse"]

    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).state == "worked"
    assert [text.split()[0] for text in commands.texts] == CHAIN_STEPS


def test_a_job_killed_before_a_long_time_asleep_is_still_closed(home: Path) -> None:
    """The lanes read only the days a job may be due for. A killed run older than that would stay open
    for good, and be shown as running."""
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)

    def killed(log: IO[str]) -> int:
        raise Killed

    commands.ends["collect"] = killed
    with pytest.raises(Killed):
        lanes.run_lane(runtime, clock, "bulk", runner=commands)

    clock.advance(20 * 86400)
    a_minute(runtime, clock, commands := Commands(clock))

    first = runs(runtime)[0]
    assert (first.job_name, first.status, first.interrupted) == ("morning_chain.collect", "failed", True)
    assert first.finished_at == eastern(6, 0, day=DAY + timedelta(days=20))
    # Once closed it isn't closed again.
    clock.advance(60)
    assert lanes.run_lane(runtime, clock, "bulk", runner=commands).runs == []


def test_a_job_that_is_over_leaves_its_log_file_closed(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    logs: list[IO[str]] = []

    def kept(runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
        logs.append(log)
        if command[0] == "parse":
            raise Killed
        return commands(runtime, command, log)

    with pytest.raises(Killed):
        lanes.run_lane(runtime, clock, "bulk", runner=kept)

    assert len(logs) == 3 and all(log.closed for log in logs)


def test_a_minute_job_started_by_hand_does_not_read_the_whole_run_log(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(12, 0))
    # The first run of all has no counter to take its ID from, so it does read the log.
    lanes.run_by_hand(runtime, clock, "timed_pulls", runner=Commands(clock))
    since: list[object] = []
    read = run_log.read

    def noted(paths: Paths, day: date | None = None) -> list[run_log.Run]:
        since.append(day)
        return read(paths, day)

    monkeypatch.setattr(run_log, "read", noted)
    lanes.run_by_hand(runtime, clock, "timed_pulls", runner=Commands(clock))
    assert since and None not in since


def test_run_ids_carry_on_from_the_files_when_the_counter_is_lost(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    runtime.paths.job_runs_id_file.unlink()

    clock.time = eastern(10, 0)
    lanes.run_lane(runtime, clock, "run", runner=commands)

    assert [run.run_id for run in runs(runtime)] == [1, 2, 3, 4, 5, 6, 7]


def test_a_lane_that_is_not_one_of_the_four_is_refused(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    with pytest.raises(lanes.SchedulerError, match="no lane called night"):
        lanes.run_lane(runtime, FakeClock(), "night")  # type: ignore[arg-type]
