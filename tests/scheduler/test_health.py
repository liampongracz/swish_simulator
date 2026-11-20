"""The daily health summary: each item, the file it is kept in and its rows in the database."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import LANES, Runtime, files
from swish.db import migrate, visit, visit_log
from swish.scheduler import health, lanes, queries, run_log
from swish.scheduler.health import Item
from tests.helpers import FakeClock
from tests.scheduler.helpers import CHAIN, DAY, Commands, eastern, runtime_with

YESTERDAY = DAY - timedelta(days=1)
SEVEN = eastern(7, 0)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return runtime_with(home, CHAIN)


def beat(runtime: Runtime, at: datetime) -> None:
    runtime.paths.lanes.mkdir(parents=True, exist_ok=True)
    for lane in LANES:
        lanes._beat(runtime, lane, at, "worked")


def morning(runtime: Runtime, commands: Commands, until: datetime) -> None:
    """Start the bulk lane each minute from 6:00 AM."""
    at = eastern(6, 0, 2)
    while at <= until:
        commands.clock.time = at
        lanes.run_lane(runtime, commands.clock, "bulk", runner=commands)
        at += MINUTE


def test_a_home_where_nothing_has_run_yet(runtime: Runtime) -> None:
    items = health.summarize(runtime, DAY, SEVEN)

    assert [(item.item, item.status, item.message) for item in items] == [
        ("pulls", "warn", f"{YESTERDAY} has no plan."),
        ("credits", "ok", None),
        ("lanes", "fail", "Cron is not starting: fetch, react, run, bulk."),
        ("morning_chain", "ok", None),
        ("backups", "warn", "No backup target is set, so the archive has only the copy on this laptop."),
        ("disk", "ok", None),
    ]
    assert [health.line(item) for item in items[:3]] == [
        f"  warn pulls          {YESTERDAY} has no plan.",
        "  ok   credits",
        "  fail lanes          Cron is not starting: fetch, react, run, bulk.",
    ]


def test_the_lanes_item_names_a_silent_lane_a_job_that_timed_out_and_a_long_wait(runtime: Runtime) -> None:
    beat(runtime, SEVEN)
    assert health.lane_health(runtime, DAY, SEVEN).status == "ok"

    lanes._beat(runtime, "run", SEVEN - 6 * MINUTE, "worked")
    silent = health.lane_health(runtime, DAY, SEVEN)
    assert (silent.status, silent.message) == ("fail", "Cron is not starting: run.")
    assert silent.value["last_start"]["run"] == (SEVEN - 6 * MINUTE).isoformat()

    beat(runtime, SEVEN)
    started = eastern(6, 0, day=YESTERDAY)
    run = run_log.start(
        runtime.paths,
        job_name="morning_chain.parse",
        lane="bulk",
        target=YESTERDAY,
        due_at=started,
        attempt=1,
        trigger="schedule",
        started_at=started,
        code_commit="0123abc",
    )
    run_log.finish(run, finished_at=started + 30 * MINUTE, status="timed_out")
    slow = health.lane_health(runtime, DAY, SEVEN)
    assert (slow.status, slow.message) == ("warn", "Since yesterday morning 1 job ran into the time limit.")
    assert slow.value["timed_out"] == ["morning_chain.parse"]


def test_a_visit_that_waited_long_for_the_database_is_a_warning(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    beat(runtime, SEVEN)
    note = visit_log.VisitNote(SEVEN, 1, "swish lane bulk", 95.4, 1.0, "swish lane react")
    monkeypatch.setattr(visit_log, "read", lambda paths, day: [note] if day == DAY else [])

    waited = health.lane_health(runtime, DAY, SEVEN)

    assert (waited.status, waited.value["longest_wait_seconds"]) == ("warn", 95.4)
    assert waited.message == "Since yesterday morning one visit waited 95 seconds for the database."


def test_the_morning_chain_item_tells_a_retry_from_a_step_that_failed(runtime: Runtime) -> None:
    commands = Commands(FakeClock(eastern(6, 0, 2)))
    commands.takes["collect"] = 20.0
    tries = iter([1, 0])
    commands.ends["collect"] = lambda log: next(tries)
    morning(runtime, commands, eastern(6, 10))

    retried = health.morning_chain(runtime, DAY, eastern(6, 10))
    assert (retried.status, retried.message) == ("warn", "This morning collect needed more than one try.")
    assert datetime.fromisoformat(retried.value["started_at"]) == eastern(6, 0, 2)
    assert retried.value["steps"]["collect"] == {"status": "success", "tries": 2, "seconds": 20}
    assert set(retried.value["steps"]) == {"collect", "buy_back", "parse", "score", "audit", "back_up"}
    assert health.chain_finished_at(runtime, DAY) is not None


def test_a_chain_with_a_failed_step_fails_and_names_what_was_skipped(runtime: Runtime) -> None:
    commands = Commands(FakeClock(eastern(6, 0, 2)))
    commands.ends["parse"] = 1
    morning(runtime, commands, eastern(7, 25))

    failed = health.morning_chain(runtime, DAY, eastern(7, 25))

    assert failed.status == "fail"
    assert failed.message == "In this morning's chain parse failed and score, audit was skipped."
    assert failed.value["steps"]["parse"]["tries"] == 4
    assert health.chain_finished_at(runtime, DAY) is None


def test_credits_under_the_reserve_and_a_full_disk_fail(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    reserve = runtime.settings.collectors.odds.reserve_credits
    counts = {"remaining": reserve - 500, "used": 17_500, "at": SEVEN.isoformat()}
    runtime.paths.odds_credits_file.write_text(json.dumps(counts))
    low = health.odds_credits(runtime, DAY, SEVEN)
    assert (low.item, low.status) == ("credits", "fail")
    assert low.message == f"{reserve - 500:,} Odds API credits remain, under the reserve of {reserve:,}."
    assert low.value == {
        "day": str(YESTERDAY),
        "reserve": reserve,
        "remaining": reserve - 500,
        "as_of": SEVEN.isoformat(),
    }

    monkeypatch.setattr(files, "free_gb", lambda folder: 12.4)
    (runtime.paths.archive / "a.json.gz").write_bytes(b"x" * 2048)
    full = health.disk(runtime, DAY, SEVEN)
    assert (full.status, full.message) == ("fail", "12 GB of disk is free, under the 20 GB needed.")
    assert full.value == {"free_gb": 12.4, "archive_gb": 0.0, "database_gb": 0.0}


def test_an_item_that_cannot_be_worked_out_is_a_failed_item(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(runtime: Runtime, day: date, now: datetime) -> Item:
        raise ValueError("a file is damaged")

    broken.__name__ = "odds_credits"
    monkeypatch.setattr(health, "ITEMS", (broken, health.disk))

    items = health.summarize(runtime, DAY, SEVEN)

    assert items[0] == Item("credits", "fail", {}, "The credits check broke: ValueError: a file is damaged")
    assert items[1].item == "disk"


def test_the_summary_is_kept_in_a_file_and_in_the_database(runtime: Runtime) -> None:
    migrate(runtime.paths)
    assert health.read(runtime.paths, DAY) is None
    items = [
        Item("pulls", "warn", {"planned": 120, "by_status": {"done": 118, "missed": 2}}, "2 were missed."),
        Item("disk", "ok", {"free_gb": 212.5}),
    ]

    health.write(runtime.paths, DAY, items, SEVEN)
    health.load(runtime.paths, DAY, items, SEVEN)

    assert health.read(runtime.paths, DAY) == items
    with visit(runtime.paths) as db:
        rows = db.execute(queries.HEALTH_CHECKS).fetchall()
    assert [(row[0], row[1], row[2], json.loads(row[3]), row[4], row[5]) for row in rows] == [
        (DAY, "disk", "ok", {"free_gb": 212.5}, None, SEVEN),
        (
            DAY,
            "pulls",
            "warn",
            {"planned": 120, "by_status": {"done": 118, "missed": 2}},
            "2 were missed.",
            SEVEN,
        ),
    ]

    # Working a day out again replaces its rows.
    again = [Item("pulls", "ok", {"planned": 120}), items[1]]
    health.write(runtime.paths, DAY, again, SEVEN + MINUTE)
    health.load(runtime.paths, DAY, again, SEVEN + MINUTE)
    with visit(runtime.paths) as db:
        rows = db.execute(queries.HEALTH_CHECKS).fetchall()
    assert [(row[1], row[2], row[4], row[5]) for row in rows] == [
        ("disk", "ok", None, SEVEN + MINUTE),
        ("pulls", "ok", None, SEVEN + MINUTE),
    ]
    assert health.read(runtime.paths, DAY) == again
