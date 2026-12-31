"""The jobs file: the repository's own loads, and one that makes no sense stops the program."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from swish.common import LANES, JobsSettings
from swish.common.settings import load_settings
from tests.helpers import repo_paths
from tests.scheduler.helpers import daily, jobs_of, minute


def test_the_repositorys_jobs_file_loads_with_the_designs_lanes(home: Path) -> None:
    jobs = load_settings(repo_paths(home)).jobs

    assert tuple(jobs.lanes) == LANES
    assert [jobs.lanes[lane].time_limit_seconds for lane in LANES] == [300, 300, 1200, 10800]
    assert jobs.daily.retry_after_seconds == [300, 900, 3600]
    assert jobs.jobs["load_run_log"].lane == "react"
    # The fetch lane never opens the database, so nothing in it may be the job that loads the log.
    assert all(job.command != ["load-run-log"] for job in jobs.jobs.values() if job.lane == "fetch")


def test_the_parsers_jobs_stand_where_the_design_puts_them(home: Path) -> None:
    jobs = load_settings(repo_paths(home)).jobs.jobs

    # The react lane lists the new files, reads the pre-game ones, and then looks for problems.
    react = [name for name, job in jobs.items() if job.lane == "react"]
    assert react.index("load_logs") < react.index("parse_timed") < react.index("watch")
    assert jobs["parse_timed"].command == ["parse", "pregame", "--limit", "50"]
    # Step 3 of the morning chain waits for the collectors, and the health summary for both.
    assert jobs["morning_chain.parse"].command == ["parse", "daily"]
    assert jobs["morning_chain.parse"].waits_for == ["morning_chain.collect"]
    assert jobs["morning_chain.check"].waits_for == [
        "morning_chain.collect",
        "morning_chain.parse",
        "morning_chain.update",
        "morning_chain.score",
        "morning_chain.back_up",
    ]
    assert jobs["afternoon_parse"].waits_for == ["afternoon_collect"]
    assert jobs["afternoon_parse"].catch_up is False


def test_the_health_summary_follows_the_back_up_step(home: Path) -> None:
    jobs = load_settings(repo_paths(home)).jobs.jobs

    # The summary then gives the age of this morning's copy, and a copy that breaks holds it back.
    bulk = [name for name, job in jobs.items() if job.lane == "bulk"]
    assert bulk.index("morning_chain.back_up") < bulk.index("morning_chain.check")
    assert bulk.index("morning_chain.check") < bulk.index("morning_chain.signal")
    assert jobs["morning_chain.back_up"].waits_for == ["morning_chain.collect"]
    assert jobs["morning_chain.signal"].waits_for == ["morning_chain.check"]


def test_the_run_queues_jobs_stand_where_the_design_puts_them(home: Path) -> None:
    settings = load_settings(repo_paths(home)).jobs
    jobs = settings.jobs

    # The react lane asks for runs once the parsers and the pricer have had the minute's files, and
    # before the watch job looks at the queue.
    react = [name for name, job in jobs.items() if job.lane == "react"]
    assert react.index("parse_timed") < react.index("price_odds") < react.index("request_runs")
    assert react.index("request_runs") < react.index("watch")
    assert jobs["request_runs"].command == ["request-runs"]
    # The run lane has the one job, due every minute.
    assert [(name, job.due, job.command) for name, job in jobs.items() if job.lane == "run"] == [
        ("projection_runs", "every_minute", ["run-projections"])
    ]
    # Step 4 of the morning chain builds at the stage the runs simulate at, and makes the working
    # copy, so no job is left that only copies.
    update = jobs["morning_chain.update"]
    assert update.command == ["features", "update", "{date}", "--stage", str(settings.runs.stage)]
    assert update.waits_for == ["morning_chain.parse"] and "working_copy" not in jobs
    # The Monday check of the week's fits follows the update that made them.
    refit = jobs["monday_chain.refit"]
    assert (refit.on, refit.command, refit.waits_for) == (
        "monday",
        ["refit", "{date}"],
        ["morning_chain.update"],
    )
    # The projection job stops taking requests well before its lane's time limit.
    assert settings.runs.stop_after_seconds < settings.lanes["run"].time_limit_seconds
    assert (settings.runs.start_within_minutes, settings.runs.late_after_minutes) == (5, 15)
    assert (settings.tidy.keep_what_if_days, settings.tidy.keep_news_days) == (7, 2)
    # The gate's five minutes for a scored run to start. A news run goes behind them.
    assert (settings.alerts.scored_wait_minutes, settings.alerts.queue_wait_minutes) == (5, 15)
    # Several games are played at once, and an idle job by a cutoff ends before cron's next start.
    assert settings.runs.games_at_once == 4 and settings.runs.stand_by_seconds < 60


def test_jobs_keep_the_order_of_the_file() -> None:
    jobs = jobs_of({"b": minute("react", "b"), "a": minute("react", "a"), "c.d": minute("react", "c")})
    assert list(jobs.jobs) == ["b", "a", "c.d"]


@pytest.mark.parametrize(
    ("jobs", "problem"),
    [
        ({"a": {"lane": "bulk", "due": "daily", "command": ["a"]}}, "a daily job needs `at`"),
        ({"a": {**minute("react", "a"), "at": "06:00"}}, "has no `at` and no `on`, and waits for nothing"),
        ({"a": daily("bulk", "6am", "a")}, "String should match pattern"),
        ({"a": daily("night", "06:00", "a")}, "Input should be 'fetch', 'react', 'run' or 'bulk'"),
        ({"a": {**daily("bulk", "06:00", "a"), "command": []}}, "at least 1 item"),
        ({"a": daily("bulk", "06:00", "a", waits_for=["b"])}, "a waits for b, which isn't a job"),
        (
            {"a": daily("bulk", "06:00", "a", waits_for=["b"]), "b": daily("bulk", "06:00", "b")},
            "a waits for b, which must be listed before it",
        ),
        (
            {"b": minute("react", "b"), "a": daily("bulk", "06:00", "a", waits_for=["b"])},
            "a waits for b, which isn't a daily job",
        ),
        (
            {
                "b": {**daily("bulk", "06:00", "b"), "catch_up": False},
                "a": daily("bulk", "06:00", "a", waits_for=["b"]),
            },
            "a catches up on missed days and waits for b, which doesn't",
        ),
        (
            {"a": daily("bulk", "06:00", "features", "update", "--stage", "3")},
            "a is run with --stage 3, and runs.stage is 2",
        ),
        ({"a": minute("react", "a", "--stage=1")}, "a is run with --stage 1, and runs.stage is 2"),
        ({"Morning Chain": minute("react", "a")}, "String should match pattern"),
        ({"a": {**minute("react", "a"), "time_limit": 5}}, "Extra inputs are not permitted"),
    ],
)
def test_a_jobs_file_that_makes_no_sense_is_turned_down(jobs: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValidationError, match=problem):
        jobs_of(jobs)


@pytest.mark.parametrize("name", ["b", "c"])
def test_the_laptop_stays_awake_only_for_a_daily_job(name: str) -> None:
    jobs = {"a": daily("bulk", "06:00", "a"), "b": minute("react", "b")}
    laptop = {"awake_for": ["a"]}
    assert JobsSettings.model_validate({"jobs": jobs, "laptop": laptop}).laptop.awake_for == ["a"]
    laptop["awake_for"].append(name)
    with pytest.raises(ValidationError, match=f"laptop.awake_for names {name}, which isn't a daily job"):
        JobsSettings.model_validate({"jobs": jobs, "laptop": laptop})


def test_every_lane_needs_its_time_limit() -> None:
    with pytest.raises(
        ValidationError, match="every lane needs a table under \\[lanes\\]; missing: run, bulk"
    ):
        JobsSettings.model_validate(
            {"lanes": {"fetch": {"time_limit_seconds": 300}, "react": {"time_limit_seconds": 300}}}
        )
