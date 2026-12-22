"""The health light and the asleep banner's facts, from the files the lanes and jobs leave."""

from pathlib import Path

import pytest

from swish.common import LANES
from swish.db import visit
from swish.scheduler.health import Item
from swish.ui.disk import read_disk_health
from swish.ui.queries import open_alerts
from tests.helpers import repo_paths, seeded_database
from tests.ui.helpers import DAY, MINUTE, NOW, ago, beat, busy_evening, open_problem, quiet_evening, summary


def test_the_light_is_green_when_the_lanes_run_and_nothing_is_open(home: Path) -> None:
    health = read_disk_health(quiet_evening(home), NOW)
    assert (health.light.color, health.light.reasons, health.asleep) == ("green", (), False)
    assert health.last_start == ago(0.5) and health.hold is None


def test_nothing_is_asked_of_the_database(home: Path) -> None:
    paths = quiet_evening(home)
    paths.database_file.unlink()
    paths.database_lock_file.unlink()
    assert read_disk_health(paths, NOW).light.color == "green"
    assert not paths.database_file.exists() and not paths.database_lock_file.exists()


def test_the_light_is_amber_for_what_waits_for_the_morning_and_for_an_item_that_warns(home: Path) -> None:
    paths = quiet_evening(home)
    open_problem(paths, "backup/old", "morning", "The backup is old.")
    light = read_disk_health(paths, NOW).light
    assert (light.color, light.reasons) == ("amber", ("The backup is old.",))
    summary(paths, Item("names", "warn", {}, "3 names wait."), Item("disk", "warn", {}))
    assert read_disk_health(paths, NOW).light.reasons == (
        "The backup is old.", "3 names wait.", "The health item disk is warn.",
    )  # fmt: skip


def test_the_light_is_red_for_an_alert_on_the_phone_a_failed_item_or_a_lane_that_stopped(home: Path) -> None:
    paths = quiet_evening(home)
    open_problem(paths, "backup/old", "morning", "The backup is old.")
    open_problem(paths, "disk/full", "now", "The disk is full.")
    light = read_disk_health(paths, NOW).light
    assert (light.color, light.reasons) == ("red", ("The disk is full.", "The backup is old."))


def test_a_failed_item_is_red(home: Path) -> None:
    paths = quiet_evening(home)
    summary(paths, Item("lanes", "fail", {}, "The run lane was silent for an hour."))
    light = read_disk_health(paths, NOW).light
    assert (light.color, light.reasons) == ("red", ("The run lane was silent for an hour.",))


def test_one_lane_that_stopped_is_red_and_the_system_is_not_asleep(home: Path) -> None:
    paths = quiet_evening(home)
    beat(paths, ago(6), LANES[2])
    health = read_disk_health(paths, NOW)
    assert not health.asleep
    assert (health.light.color, health.light.reasons) == (
        "red",
        (f"The {LANES[2]} lane isn't being started.",),
    )


def test_a_problem_that_is_only_logged_leaves_the_light_green(home: Path) -> None:
    paths = quiet_evening(home)
    open_problem(paths, "queue/slow", "log", "A run waited 3 minutes.")
    assert read_disk_health(paths, NOW).light.color == "green"


@pytest.mark.parametrize(("minutes", "asleep"), [(4.9, False), (5.1, True)])
def test_the_system_is_asleep_once_no_lane_has_started_for_five_minutes(
    home: Path, minutes: float, asleep: bool
) -> None:
    paths = quiet_evening(home)
    beat(paths, ago(minutes))
    health = read_disk_health(paths, NOW)
    assert health.asleep is asleep
    assert health.light.reasons == (("No lane is being started.",) if asleep else ())


def test_a_home_where_nothing_has_ever_run_is_asleep(home: Path) -> None:
    health = read_disk_health(repo_paths(home), NOW)
    assert health.asleep and health.last_start is None and health.light.color == "red"
    assert (health.alerts, health.summary, health.credits, health.visits) == ((), None, None, ())


def test_a_summary_that_is_more_than_a_day_old_is_amber_and_yesterdays_is_not(home: Path) -> None:
    paths = seeded_database(home)
    beat(paths, NOW)
    summary(paths, Item("disk", "ok", {}), at=ago(3 * 24 * 60))
    assert read_disk_health(paths, NOW).light.reasons == ("The newest health summary is of 2025-11-16.",)
    summary(paths, Item("disk", "ok", {}), at=ago(24 * 60))
    assert read_disk_health(paths, NOW).light.color == "green"


def test_an_alerts_file_that_cant_be_read_is_not_taken_for_an_empty_one(home: Path) -> None:
    paths = quiet_evening(home)
    paths.alerts_file.parent.mkdir(parents=True, exist_ok=True)
    paths.alerts_file.write_text("{half")
    health = read_disk_health(paths, NOW)
    assert health.alerts is None
    assert (health.light.color, health.light.reasons) == ("amber", ("The alerts file can't be read.",))


def test_the_open_alerts_are_in_the_order_of_the_databases_copy(home: Path) -> None:
    paths = quiet_evening(home)
    open_problem(paths, "queue/slow", "log", "A run waited 3 minutes.", ago(50))
    open_problem(paths, "backup/old", "morning", "The backup is 3 days old.", ago(40))
    open_problem(paths, "disk/full", "now", "The disk is full.", ago(20))
    open_problem(paths, "lane/quiet", "now", "The bulk lane is quiet.", ago(30))
    found = read_disk_health(paths, NOW).alerts
    with visit(paths) as db:
        stored = open_alerts(db)
    assert found is not None and [one.message for one in found] == [
        "The bulk lane is quiet.", "The disk is full.", "The backup is 3 days old.",
        "A run waited 3 minutes.",
    ]  # fmt: skip
    assert [(one.level, one.message, one.opened_at, one.sent_at) for one in found] == [
        (one.level, one.message, one.opened_at, one.sent_at) for one in stored
    ]


def test_the_rest_of_what_the_files_say(home: Path) -> None:
    paths = busy_evening(home)
    health = read_disk_health(paths, NOW)
    assert [one.lane for one in health.lanes if one.paused] == ["bulk"]
    assert health.credits is not None
    assert (health.credits.remaining, health.credits.used, health.credits.at) == (81234, 18766, ago(9))
    assert [(note.command, note.waited_seconds) for note in health.waits] == [("swish pricer update", 2.4)]
    assert [(note.command, note.held_seconds) for note in health.slow_visits] == [("swish parse games", 7.9)]
    # Another day's waits are read from that day's file.
    assert read_disk_health(paths, NOW, DAY.replace(day=1)).visits == ()
    paths.live_hold_file.write_text("A deploy is at work.\n")
    assert read_disk_health(paths, NOW + MINUTE).hold == "A deploy is at work."
