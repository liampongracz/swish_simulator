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
    assert jobs["morning_chain.check"].waits_for == ["morning_chain.collect", "morning_chain.parse"]
    assert jobs["afternoon_parse"].waits_for == ["afternoon_collect"]
    assert jobs["afternoon_parse"].catch_up is False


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
        ({"Morning Chain": minute("react", "a")}, "String should match pattern"),
        ({"a": {**minute("react", "a"), "time_limit": 5}}, "Extra inputs are not permitted"),
    ],
)
def test_a_jobs_file_that_makes_no_sense_is_turned_down(jobs: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValidationError, match=problem):
        jobs_of(jobs)


def test_every_lane_needs_its_time_limit() -> None:
    with pytest.raises(
        ValidationError, match="every lane needs a table under \\[lanes\\]; missing: run, bulk"
    ):
        JobsSettings.model_validate(
            {"lanes": {"fetch": {"time_limit_seconds": 300}, "react": {"time_limit_seconds": 300}}}
        )
