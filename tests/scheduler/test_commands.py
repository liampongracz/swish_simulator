"""The commands for the lanes: `swish lane`, `run`, `pause`, `resume` and `status`."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import queries as archive_queries
from swish.cli import app
from swish.collectors import cli as collectors_cli
from swish.common import start
from swish.db import visit, visit_log
from swish.parsers import cli as parsers_cli
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import lanes, queries, run_log, status
from tests.collectors.helpers import SavedResponses
from tests.helpers import FakeClock
from tests.scheduler.helpers import CHAIN, DAY, Commands, eastern, runtime_with

# These tests were written when every report of the day was collected, and most start before the
# first one the settings now name.
pytestmark = pytest.mark.usefixtures("reports_all_day")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock(eastern(9, 0))
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(collectors_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(parsers_cli, "new_now", clock.now)
    return clock


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> SavedResponses:
    """Saved responses in place of the network, for the fetch lane's timed pulls."""
    responses = SavedResponses()
    monkeypatch.setattr(collectors_cli, "new_transport", lambda: responses)
    return responses


@pytest.fixture
def swish(home: Path, clock: FakeClock, transport: SavedResponses) -> CliRunner:
    """The swish command in a home that `doctor` has set up, with its database built."""
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    assert runner.invoke(app, ["db", "seed"]).exit_code == 0
    return runner


MORNING_MESSAGE = "morning_message for 2026-11-19: partial: not sent: Pushover is not set up\n"


def job_run_rows() -> list[tuple[object, ...]]:
    with visit(start().paths) as db:
        return [(row[1], row[2], row[6], row[9]) for row in db.execute(queries.JOB_RUNS).fetchall()]


def test_a_lane_prints_a_line_for_each_run_it_wrote_down_and_nothing_otherwise(
    swish: CliRunner, clock: FakeClock, transport: SavedResponses
) -> None:
    # The fetch lane's first start of the day fetches the injury reports issued since 6:00 AM.
    fetch = swish.invoke(app, ["lane", "fetch"])
    assert (fetch.exit_code, fetch.output) == (0, "timed_pulls: success: 12 saved\n")
    assert transport.asked() == ["injury_report"] * 12
    # The 9:00 report is asked for once it has had a moment to be posted.
    clock.advance(60)
    assert swish.invoke(app, ["lane", "fetch"]).output == "timed_pulls: success: 1 saved\n"
    # After that nothing is due, and a start that has nothing to do prints nothing.
    clock.advance(60)
    # The react lane's first start lists the fetch lane's files. It is past 7:30 AM, so it also sends the
    # morning message, which has no Pushover keys to go with in a test.
    listed = "load_logs: success: 13 new files listed, 97 pulls brought up to date\n"
    assert swish.invoke(app, ["lane", "react"]).output == listed + MORNING_MESSAGE
    for lane in ("fetch", "react", "run"):
        result = swish.invoke(app, ["lane", lane])
        assert (result.exit_code, result.output) == (0, ""), result.output
    assert len(transport.requests) == 13
    paths = start().paths
    # The react lane listed the fetch lane's files in the database, which the fetch lane never opens.
    with visit(paths) as db:
        assert len(db.execute(archive_queries.KNOWN_FILES).fetchall()) == 13

    # It is past 6:00 AM, so the bulk lane runs the morning's collect step. The responses saved for
    # this test stand in for the real ones: its injury reports aren't PDFs, and every game has the
    # same box score. So the parse step says that it couldn't read them and ends badly, and the
    # update, the check and the signal wait for it.
    bulk = swish.invoke(app, ["lane", "bulk"])
    assert bulk.exit_code == 0, bulk.output
    collect, parse, back_up = bulk.output.splitlines()
    assert re.fullmatch(r"morning_chain.collect for 2026-11-19: success: \d+ saved, for 2026-11-19", collect)
    assert parse == "morning_chain.parse for 2026-11-19: failed: ended badly: games, injuries"
    assert back_up == "morning_chain.back_up for 2026-11-19: partial: not backed up: no backup target is set"
    assert swish.invoke(app, ["lane", "bulk"]).output == ""

    # Five minutes on the step is tried again. Each file it couldn't read is marked so, and isn't read
    # twice, so this time it has nothing to read and the rest of the chain follows: the update, which
    # makes the working copy, the scoring of the last days' live runs, of which there are none, then
    # the check and the signal.
    clock.advance(300)
    parse, update, score, check, signal = swish.invoke(app, ["lane", "bulk"]).output.splitlines()
    assert re.fullmatch(
        r"morning_chain.parse for 2026-11-19: success: every parser run, in \d+ seconds?", parse
    )
    assert update.startswith("morning_chain.update for 2026-11-19: success: ")
    assert score == "morning_chain.score for 2026-11-19: success: no live run to score"
    assert check.startswith("morning_chain.check for 2026-11-19: success: ")
    assert signal == "morning_chain.signal for 2026-11-19: partial: not sent: healthchecks.io is not set up"

    assert all(lanes.heartbeat(paths, lane) is not None for lane in ("fetch", "react", "run", "bulk"))
    assert [run.job_name for run in run_log.read(paths)] == [
        "timed_pulls",
        "timed_pulls",
        "load_logs",
        "morning_message",
        "morning_chain.collect",
        "morning_chain.parse",
        "morning_chain.back_up",
        "morning_chain.parse",
        "morning_chain.update",
        "morning_chain.score",
        "morning_chain.check",
        "morning_chain.signal",
    ]
    assert paths.database_working_file.is_file()


def test_a_lane_that_does_not_exist_is_turned_down(swish: CliRunner) -> None:
    result = swish.invoke(app, ["lane", "night"])
    assert result.exit_code == 2
    assert "There is no lane called night. The lanes are fetch, react, run, bulk." in result.output


def test_run_starts_a_job_by_hand_and_the_react_lane_loads_its_row(
    swish: CliRunner, clock: FakeClock
) -> None:
    result = swish.invoke(app, ["run", "load_run_log"])

    assert result.exit_code == 0, result.output
    assert "load_run_log: success" in result.output
    paths = start().paths
    assert f"Its log is {paths.logs / DAY.isoformat() / 'load_run_log-1.log'}" in result.output.replace(
        "\n", ""
    )
    (run,) = run_log.read(paths)
    assert (run.trigger, run.status, run.lane) == ("manual", "success", "react")
    # The load ran while its own run was still going, so its row says so until the next load.
    assert job_run_rows() == [("load_run_log", "react", "manual", "running")]

    clock.advance(60)
    assert swish.invoke(app, ["lane", "react"]).output == MORNING_MESSAGE
    assert job_run_rows() == [("load_run_log", "react", "manual", "success")]


def test_run_says_when_a_job_does_not_exist_or_fails(swish: CliRunner, home: Path) -> None:
    unknown = swish.invoke(app, ["run", "morning_chain"])
    assert unknown.exit_code == 1
    assert (
        "There is no job called morning_chain. The jobs are: keep_awake, timed_pulls, pulse, load_logs, "
        "parse_timed, price_odds, request_runs, load_run_log, watch, morning_message, projection_runs, "
        "morning_chain.collect, morning_chain.parse, morning_chain.update, morning_chain.score, "
        "morning_chain.back_up, morning_chain.check, morning_chain.signal, afternoon_collect, "
        "afternoon_parse, monday_chain.refit, monday_chain.export, monday_chain.tidy."
    ) in str(unknown.exception)

    # With no database to load into, the job fails, and the command says where its log is.
    start().paths.database_file.unlink()
    failed = swish.invoke(app, ["run", "load_run_log"])
    assert failed.exit_code == 1
    assert "load_run_log: failed" in failed.output
    assert "Its log is" in failed.output


def test_pause_leaves_the_fetch_lane_running_unless_it_is_named(swish: CliRunner) -> None:
    paused = swish.invoke(app, ["pause"])
    assert paused.output.splitlines() == [
        "react: paused",
        "run: paused",
        "bulk: paused",
        "fetch: left running, so no timed pull is missed",
    ]
    paths = start().paths
    assert [lanes.paused(paths, lane) for lane in ("fetch", "react", "run", "bulk")] == [
        False,
        True,
        True,
        True,
    ]
    assert "Paused at 2026-11-19 09:00 Eastern." in paths.lane_pause_file("bulk").read_text()

    assert swish.invoke(app, ["pause", "fetch", "react"]).output.splitlines() == [
        "fetch: paused",
        "react: was paused already",
    ]
    assert swish.invoke(app, ["lane", "fetch"]).output == ""
    beat = lanes.heartbeat(paths, "fetch")
    assert beat is not None
    assert beat.state == "paused"

    assert swish.invoke(app, ["resume", "bulk"]).output.splitlines() == ["bulk: resumed"]
    assert swish.invoke(app, ["resume"]).output.splitlines() == [
        "fetch: resumed",
        "react: resumed",
        "run: resumed",
        "bulk: wasn't paused",
    ]
    assert not any(lanes.paused(paths, lane) for lane in ("fetch", "react", "run", "bulk"))

    everything = swish.invoke(app, ["pause", "--all"])
    assert everything.output.splitlines() == ["fetch: paused", "react: paused", "run: paused", "bulk: paused"]
    assert swish.invoke(app, ["pause", "night"]).exit_code == 2


def test_status_shows_the_lanes_and_todays_runs(swish: CliRunner, clock: FakeClock) -> None:
    before = swish.invoke(app, ["status"])
    assert before.exit_code == 0, before.output
    assert before.output.splitlines()[:8] == [
        "Thursday November 19, 09:00 Eastern, in test",
        "",
        "Lanes",
        "  fetch  never started here",
        "  react  never started here",
        "  run    never started here",
        "  bulk   never started here",
        "",
    ]

    swish.invoke(app, ["lane", "fetch"])
    swish.invoke(app, ["run", "load_run_log"])
    swish.invoke(app, ["pause", "bulk"])
    clock.advance(40)
    after = swish.invoke(app, ["status"]).output
    # The fetch lane's pulls took a few seconds on this clock, one for each wait between requests.
    assert re.search(r"  fetch  last started \d\d seconds ago\n", after)
    assert re.search(r"  09:00  timed_pulls +success +\d+ s  12 rows  12 saved\n", after), after
    assert "  bulk   never started here, paused" in after
    assert "  09:00  load_run_log" in after
    assert "success" in after
    assert after.rstrip().endswith(
        "Daily jobs not done\n"
        "  morning_message for 2026-11-19: due now, try 1\n"
        "  morning_chain.collect for 2026-11-19: due now, try 1\n"
        "  morning_chain.parse for 2026-11-19: waits for morning_chain.collect\n"
        "  morning_chain.update for 2026-11-19: waits for morning_chain.parse\n"
        "  morning_chain.score for 2026-11-19: waits for morning_chain.parse\n"
        "  morning_chain.back_up for 2026-11-19: waits for morning_chain.collect\n"
        "  morning_chain.check for 2026-11-19: waits for morning_chain.collect\n"
        "  morning_chain.signal for 2026-11-19: waits for morning_chain.check\n"
        "\n"
        "Open problems\n"
        "  none\n"
        "  Pushover is not set up, so nothing reaches the phone.\n"
        "\n"
        "Healthchecks: not set up."
    )

    swish.invoke(app, ["lane", "bulk"])
    assert "morning_chain.collect for 2026-11-19: due now" in swish.invoke(app, ["status"]).output
    swish.invoke(app, ["resume", "bulk"])
    swish.invoke(app, ["lane", "bulk"])
    swish.invoke(app, ["lane", "react"])
    # The injury reports saved for this test aren't PDFs, so the parse step ends badly, the steps after
    # it wait, and the watch job tells of the reports.
    waiting = swish.invoke(app, ["status"]).output
    assert (
        "Daily jobs not done\n"
        "  morning_chain.parse for 2026-11-19: failed, to be tried again at 09:07\n"
        "  morning_chain.update for 2026-11-19: waits for morning_chain.parse\n"
        "  morning_chain.score for 2026-11-19: waits for morning_chain.parse\n"
        "  morning_chain.check for 2026-11-19: waits for morning_chain.parse\n"
        "  morning_chain.signal for 2026-11-19: waits for morning_chain.check\n"
        "\n"
        "Run queue, as of 0 seconds ago\n"
        "  nothing waiting\n"
        "\n"
        "Open problems\n"
        "  since Nov 19 09:02, not sent: 12 injury reports fetched in the last day couldn't be read, so "
        "nothing of them is in the tables. The newest is archive/nba_injury/injury_report/2026-27/"
        "2026-11-19/report-0845AM_20261119T140011Z.pdf: The report can't be opened as a PDF:"
    ) in waiting
    # The second try has nothing left to read, since each report is marked as one that can't be.
    clock.advance(300)
    swish.invoke(app, ["lane", "bulk"])
    assert (
        "Daily jobs not done\n  none\n\nRun queue, as of 5 minutes ago\n  nothing waiting\n\n"
        "Open problems\n  since Nov 19 09:02" in swish.invoke(app, ["status"]).output
    )


def test_status_says_where_each_daily_job_stands(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    clock = FakeClock(eastern(6, 0))
    commands = Commands(clock)
    commands.takes = {"collect": 130.0}
    commands.ends["parse"] = 1
    for lane in ("fetch", "react", "run"):
        lanes.run_lane(runtime, clock, lane, runner=commands)
    lanes.run_lane(runtime, clock, "bulk", runner=commands)
    started = run_log.start(
        runtime.paths,
        job_name="morning_run",
        lane="run",
        target=DAY - timedelta(days=1),
        due_at=None,
        attempt=1,
        trigger="manual",
        started_at=clock.now(),
        code_commit=None,
    )
    clock.time = eastern(6, 6)

    lines = status.lines(runtime, clock.now())

    assert lines[2:7] == [
        "Lanes",
        "  fetch  last started 6 minutes ago, NOT BEING STARTED",
        "  react  last started 6 minutes ago, NOT BEING STARTED",
        "  run    last started 6 minutes ago, NOT BEING STARTED, running morning_run for 4 min",
        "  bulk   last started 6 minutes ago, NOT BEING STARTED",
    ]
    assert lines[8] == "Runs today"
    assert lines[9].split() == ["06:00", "morning_chain.collect", "for", "2026-11-19", "success", "2", "min"]
    assert lines[11].split(maxsplit=7) == [
        *["06:02", "morning_chain.parse", "for", "2026-11-19", "failed", "0", "s"],
        "Its command ended with code 1 and printed nothing.",
    ]
    assert "  morning_chain.parse for 2026-11-19: failed, to be tried again at 06:07" in lines
    assert "  morning_chain.score for 2026-11-19: waits for morning_chain.parse" in lines
    assert "  morning_chain.audit for 2026-11-19: waits for morning_chain.score" in lines
    assert not any("morning_run for 2026-11-19" in line for line in lines)
    assert started.status == "running"


def test_status_reports_the_days_long_waits_for_the_database(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The record names the program by its command line, which here would be the test runner's.
    monkeypatch.setattr(visit_log, "this_program", lambda: "swish lane react")
    runtime = runtime_with(home, CHAIN)
    now = datetime.now(UTC)
    assert not any(line == "Database" for line in status.lines(runtime, now))

    visit_log.record(runtime.paths, waited=1.25, held=0.1, waited_for="swish lane bulk (process 71)")
    visit_log.record(runtime.paths, waited=7.5, held=0.2, waited_for="swish collect daily (process 80)")
    visit_log.record(runtime.paths, waited=0.0, held=9.0, waited_for=None)

    lines = status.lines(runtime, now)
    database = lines[lines.index("Database") :]
    here = "in tests.scheduler.test_commands.test_status_reports_the_days_long_waits_for_the_database"
    said = database[1].replace(f"in {__name__}.", "in tests.scheduler.test_commands.")
    assert said == (
        f"  2 waits of a second or more today. The longest was 7.5 s, by swish lane react, {here}, waiting "
        "for swish collect daily (process 80)."
    )
    assert database[2].startswith(
        "  1 visit over 5 seconds today. The slowest was 9.0 s, by swish lane react"
    )
