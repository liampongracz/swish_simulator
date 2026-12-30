"""Scheduler step J5: the morning chain through the real bulk lane, with the collectors' daily run as
its first step.

The lane, the jobs file's rules and `swish collect daily` are the real ones. Saved responses stand in
for the network, and the test sets the clock.
"""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.collectors import cli as collectors_cli
from swish.collectors import plans
from swish.collectors.fetcher import NoAnswerError
from swish.common import Runtime, start
from swish.common.settings import JobsSettings
from swish.parsers import cli as parsers_cli
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import lanes, run_log
from swish.scheduler.run_log import Run
from tests.collectors.helpers import SavedResponses, eastern, two_games_a_day
from tests.helpers import FakeClock
from tests.scheduler.helpers import daily, minute, told


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """Friday 13 November at 6:00 AM Eastern."""
    clock = FakeClock(eastern(13, 6, 0))
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(collectors_cli, "new_clock", lambda: clock)
    return clock


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> SavedResponses:
    """Saved responses, with two games on each date."""
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    monkeypatch.setattr(collectors_cli, "new_transport", lambda: responses)
    return responses


@pytest.fixture
def runtime(
    home: Path, clock: FakeClock, transport: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> Runtime:
    """A home that `doctor` has set up, with its database built and the repository's own jobs file.

    The saved responses give every game the same box score, which no parser can load as that game. So
    the chain's parse step runs here with no parser in it, and ends well. Its own tests are in
    tests/parsers/test_parse_runs.py, and tests/scheduler/test_commands.py runs it through the lane.
    """
    monkeypatch.setattr(parsers_cli, "new_now", clock.now)
    monkeypatch.setattr(parsers_cli, "_steps", lambda context, limit=None: {})
    for command in (["doctor"], ["db", "migrate"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    return start()


def bulk(runtime: Runtime, clock: FakeClock, at: datetime) -> list[Run]:
    """One start of the bulk lane at this time. Returns the runs it wrote down."""
    clock.time = at
    report = lanes.run_lane(runtime, clock, "bulk")
    assert report.state == "worked"
    return list(report.runs)


def complete(runtime: Runtime, day: int) -> bool:
    plan = plans.read_plan(runtime.paths, date(2026, 11, day))
    return plan is not None and plan.complete


def test_the_real_jobs_file_starts_the_chain_with_the_collectors_daily_run(runtime: Runtime) -> None:
    jobs = runtime.settings.jobs.jobs
    assert [name for name, job in jobs.items() if job.lane == "bulk"] == [
        "morning_chain.collect",
        "morning_chain.parse",
        "morning_chain.update",
        "morning_chain.score",
        "morning_chain.back_up",
        "morning_chain.check",
        "morning_chain.signal",
        "afternoon_collect",
        "afternoon_parse",
        "monday_chain.refit",
        "monday_chain.export",
        "monday_chain.tidy",
    ]
    assert jobs["morning_chain.parse"].waits_for == ["morning_chain.collect"]
    assert jobs["morning_chain.update"].waits_for == ["morning_chain.parse"]
    assert jobs["morning_chain.check"].waits_for == [
        "morning_chain.collect",
        "morning_chain.parse",
        "morning_chain.update",
        "morning_chain.score",
        "morning_chain.back_up",
    ]
    assert jobs["morning_chain.back_up"].waits_for == ["morning_chain.collect"]
    assert (jobs["monday_chain.export"].on, jobs["monday_chain.tidy"].waits_for) == (
        "monday",
        ["monday_chain.export"],
    )
    assert jobs["morning_chain.signal"].waits_for == ["morning_chain.check"]
    collect = jobs["morning_chain.collect"]
    assert (collect.lane, collect.due, collect.at, collect.command) == (
        "bulk",
        "daily",
        "06:00",
        ["collect", "daily"],
    )
    # The same run again in the early afternoon, for today only, so a game file the NBA hadn't filled
    # in by the morning is tried again before the next morning can give up on it.
    again = jobs["afternoon_collect"]
    assert (again.lane, again.due, again.at, again.command, again.catch_up) == (
        "bulk",
        "daily",
        "13:00",
        ["collect", "daily"],
        False,
    )


def test_after_two_days_asleep_the_chain_covers_both_days_in_order(
    runtime: Runtime, clock: FakeClock, transport: SavedResponses
) -> None:
    friday = bulk(runtime, clock, eastern(13, 6, 0))
    # Friday morning: the chain's steps, with the update making the working copy. Neither a backup
    # target nor healthchecks.io is set up in a test, so those two steps say they did nothing and
    # count as done.
    assert [told(run) for run in friday] == [
        ("morning_chain.collect", "2026-11-13", "success", 1, "schedule"),
        ("morning_chain.parse", "2026-11-13", "success", 1, "schedule"),
        ("morning_chain.update", "2026-11-13", "success", 1, "schedule"),
        ("morning_chain.score", "2026-11-13", "success", 1, "schedule"),
        ("morning_chain.back_up", "2026-11-13", "partial", 1, "schedule"),
        ("morning_chain.check", "2026-11-13", "success", 1, "schedule"),
        ("morning_chain.signal", "2026-11-13", "partial", 1, "schedule"),
    ]
    assert runtime.paths.database_working_file.is_file()
    # The files of four games, the 30 team rosters and the transaction log.
    assert (friday[0].rows_written, friday[0].message) == (63, "63 saved, for 2026-11-13")
    assert bulk(runtime, clock, eastern(13, 6, 5)) == []

    # The laptop sleeps through Saturday and Sunday and wakes on Monday at 9:30 AM.
    transport.requests.clear()
    monday = bulk(runtime, clock, eastern(16, 9, 30))

    # Each missed day gets its steps, oldest first, and then today does. Today is a Monday, so the
    # weekly jobs follow: the check of the week's fits, the export, which has no backup to copy to,
    # and the tidy step.
    daily_jobs = (
        "morning_chain.collect",
        "morning_chain.parse",
        "morning_chain.update",
        "morning_chain.score",
        "morning_chain.back_up",
        "morning_chain.check",
        "morning_chain.signal",
    )
    not_set_up = ("morning_chain.back_up", "morning_chain.signal", "monday_chain.export")
    assert [(run.job_name, str(run.target), run.status, run.trigger) for run in monday] == [
        (job, day, "partial" if job in not_set_up else "success", trigger)
        for day, trigger in (
            ("2026-11-14", "catch_up"),
            ("2026-11-15", "catch_up"),
            ("2026-11-16", "schedule"),
        )
        for job in (
            *daily_jobs,
            *(
                ("monday_chain.refit", "monday_chain.export", "monday_chain.tidy")
                if day.endswith("16")
                else ()
            ),
        )
    ]
    export = next(run for run in monday if run.job_name == "monday_chain.export")
    assert export.message == "exported, not copied: no backup target is set"
    assert (runtime.paths.exports / "2026-11-16" / "ops.job_runs.parquet").is_file()
    # The collectors plan from the first day that isn't complete, so the first run fetched the games of
    # all three nights in date order, and the two after it found nothing left but the schedule to ask.
    first, second, third = (run for run in monday if run.job_name == "morning_chain.collect")
    assert first.message is not None and first.message.endswith("for 2026-11-13 to 2026-11-16")
    assert first.rows_written is not None and first.rows_written > 3 * 16
    assert (second.rows_written, third.rows_written) == (0, 0)
    assert all(complete(runtime, day) for day in (13, 14, 15))
    # The rosters were asked for once, for today: one can't be fetched as it stood on a day slept
    # through. Today is a Monday, so the reference files that change slowly were fetched with them.
    asked = transport.asked("stats.nba.com")
    assert asked.count("commonteamroster") == 30
    weekly = ("playerindex", "drafthistory", "draftcombinestats", "leaguedashplayerstats")
    assert [asked.count(endpoint) for endpoint in weekly] == [1, 1, 1, 1]
    # Its log lists each night's games as they were fetched, the oldest night first.
    log = lanes.log_file(runtime.paths, first)
    assert log is not None
    nights = re.findall(r"^\[\d/\d\] (2026-11-\d\d) \S+ +at \S+ +8 saved$", log.read_text(), re.MULTILINE)
    assert nights == ["2026-11-13"] * 2 + ["2026-11-14"] * 2 + ["2026-11-15"] * 2
    assert bulk(runtime, clock, eastern(16, 9, 31)) == []


def test_a_step_made_to_fail_holds_back_only_the_steps_that_wait_for_it(
    runtime: Runtime, clock: FakeClock, transport: SavedResponses
) -> None:
    # The real collect step, a step that waits for it, a step that waits for that, and one that waits
    # for nothing.
    jobs = JobsSettings.model_validate(
        {
            "jobs": {
                "morning_chain.collect": daily("bulk", "06:00", "collect", "daily"),
                "morning_chain.update": daily(
                    "bulk", "06:00", "db", "copy", waits_for=["morning_chain.collect"]
                ),
                "morning_chain.check": daily(
                    "bulk", "06:00", "db", "status", waits_for=["morning_chain.update"]
                ),
                "tidy": daily("bulk", "06:00", "db", "seed"),
                "load_run_log": minute("react", "load-run-log"),
            }
        }
    )
    runtime = Runtime(
        paths=runtime.paths,
        checkout=runtime.checkout,
        settings=runtime.settings.model_copy(update={"jobs": jobs}),
    )
    # The network is down all Friday: no request gets an answer.
    transport.instead["scheduleleaguev2"] = [NoAnswerError("no network")] * 100

    first = bulk(runtime, clock, eastern(13, 6, 0))
    # The collect step fails. The step that waits for nothing runs all the same.
    assert [told(run) for run in first] == [
        ("morning_chain.collect", "2026-11-13", "failed", 1, "schedule"),
        ("tidy", "2026-11-13", "success", 1, "schedule"),
    ]
    assert first[0].message is not None
    assert first[0].message.startswith("No schedule is saved and none could be fetched")

    # It is tried again after 5, 15 and 60 minutes, and nothing that waits for it has started.
    tries: list[Run] = []
    at = first[0].finished_at
    for wait in (5, 15, 60):
        assert at is not None
        assert bulk(runtime, clock, at + timedelta(minutes=wait) - timedelta(seconds=1)) == []
        tries.extend(bulk(runtime, clock, at + timedelta(minutes=wait)))
        at = tries[-1].finished_at if wait < 60 else None
    # After the last try it is given up for the day, and the same start of the lane writes each step
    # behind it down as skipped.
    assert [told(run) for run in tries] == [
        ("morning_chain.collect", "2026-11-13", "failed", 2, "retry"),
        ("morning_chain.collect", "2026-11-13", "failed", 3, "retry"),
        ("morning_chain.collect", "2026-11-13", "failed", 4, "retry"),
        ("morning_chain.update", "2026-11-13", "skipped", 1, "schedule"),
        ("morning_chain.check", "2026-11-13", "skipped", 1, "schedule"),
    ]
    assert tries[3].message == "It waits for morning_chain.collect, which did not succeed."
    assert tries[4].message == "It waits for morning_chain.update, which did not succeed."
    assert bulk(runtime, clock, eastern(13, 20, 0)) == []

    # On Saturday the network is back. Friday's steps get a fresh set of tries and run before Saturday's.
    transport.instead.clear()
    saturday = bulk(runtime, clock, eastern(14, 6, 0))
    assert [told(run) for run in saturday] == [
        ("morning_chain.collect", "2026-11-13", "success", 5, "retry"),
        ("morning_chain.update", "2026-11-13", "success", 1, "catch_up"),
        ("morning_chain.check", "2026-11-13", "success", 1, "catch_up"),
        ("morning_chain.collect", "2026-11-14", "success", 1, "schedule"),
        ("morning_chain.update", "2026-11-14", "success", 1, "schedule"),
        ("morning_chain.check", "2026-11-14", "success", 1, "schedule"),
        ("tidy", "2026-11-14", "success", 1, "schedule"),
    ]
    assert len(run_log.read(runtime.paths)) == 14
