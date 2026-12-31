"""The morning message: what it says on a good day and on a bad one."""

from datetime import timedelta
from pathlib import Path

import pytest

from swish.common import Runtime
from swish.scheduler import alerts, health, lanes, morning
from swish.scheduler.alerts import Book, Problem
from swish.scheduler.health import Item
from tests.helpers import FakeClock
from tests.scheduler.helpers import CHAIN, DAY, Commands, eastern, runtime_with

HALF_PAST_SEVEN = eastern(7, 30, 3)
OK = [
    Item("pulls", "ok", {"planned": 132, "by_status": {"done": 120, "unchanged": 12}}),
    Item("credits", "ok", {}),
    Item("lanes", "ok", {}),
]


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return runtime_with(home, CHAIN)


def test_a_good_day_is_one_line(runtime: Runtime) -> None:
    commands = Commands(FakeClock(eastern(6, 0, 2)))
    for minutes in range(3):
        commands.clock.time = eastern(6, minutes, 2)
        lanes.run_lane(runtime, commands.clock, "bulk", runner=commands)
    health.write(runtime.paths, DAY, OK, eastern(6, 2))

    message = morning.build(runtime, Book(), HALF_PAST_SEVEN)

    assert message == alerts.Message(
        "swish: Thu Nov 19",
        "All good. Yesterday's pulls: 132 made, none missed. The morning chain finished at 6:00 AM.",
    )


def test_a_bad_day_lists_the_open_problems_and_the_items_that_are_not_ok(runtime: Runtime) -> None:
    book = Book()
    night = eastern(23, 40) - timedelta(days=1)
    found = [
        Problem("lane_stopped/bulk", "now", "Cron hasn't started the bulk lane."),
        Problem("snapshot_missed/2026-11-18/7", "morning", "The 5:00 PM snapshot was missed."),
        Problem("host_stopped/stats.nba.com", "log", "stats.nba.com is stopped."),
    ]
    alerts.record(book, found, {"lane_stopped", "snapshot_missed", "host_stopped"}, night)
    # A problem that cleared in the night is not in the message.
    alerts.record(book, [Problem("disk_low", "now", "The disk is low.")], {"disk_low"}, night)
    alerts.record(book, [], {"disk_low"}, eastern(2, 0))
    items = [*OK, Item("morning_chain", "fail", {}, "In this morning's chain parse failed.")]
    health.write(runtime.paths, DAY, items, eastern(6, 30))

    message = morning.build(runtime, book, HALF_PAST_SEVEN)

    assert message.title == "swish: Thu Nov 19"
    assert message.text == (
        "3 things to look at.\n"
        "- Cron hasn't started the bulk lane.\n"
        "- The 5:00 PM snapshot was missed.\n"
        "- In this morning's chain parse failed."
    )
    # The alerts it carried count as sent, so they don't follow it to the phone one by one.
    assert message.alert_ids == (1, 2)
    alerts.sent(book, message, HALF_PAST_SEVEN, counts=False)
    book.morning_message_for = DAY
    assert alerts.to_send(book, HALF_PAST_SEVEN, runtime.settings.jobs.alerts) == []
    assert book.sent == []


def test_an_ok_item_with_something_to_say_is_left_out(runtime: Runtime) -> None:
    items = [*OK, Item("drift", "ok", {}, "Gathering sample (12/30 bets).")]
    health.write(runtime.paths, DAY, items, eastern(6, 30))
    message = morning.build(runtime, Book(), HALF_PAST_SEVEN)
    assert message.text.startswith("All good.") and "Gathering" not in message.text


def test_a_morning_without_a_health_summary_says_so(runtime: Runtime) -> None:
    message = morning.build(runtime, Book(), HALF_PAST_SEVEN)
    assert message.text == (
        "1 thing to look at.\n"
        "- The morning chain's check step hasn't run today, so there is no health summary."
    )


def test_a_health_summary_with_nothing_in_it_is_not_a_good_day(runtime: Runtime) -> None:
    health.write(runtime.paths, DAY, [], eastern(6, 30))
    message = morning.build(runtime, Book(), HALF_PAST_SEVEN)
    assert message.text == (
        "1 thing to look at.\n- Today's health summary has nothing in it, so nothing says that all is well."
    )


def test_an_item_that_is_not_ok_is_named_even_with_no_words_of_its_own(runtime: Runtime) -> None:
    items = [*OK, Item("disk", "fail", {}), Item("backups", "warn", {}, "")]
    health.write(runtime.paths, DAY, items, eastern(6, 30))
    message = morning.build(runtime, Book(), HALF_PAST_SEVEN)
    assert message.text == (
        "2 things to look at.\n"
        "- The disk check failed and says no more. `uv run swish health` shows it.\n"
        "- The backups check warns and says no more. `uv run swish health` shows it."
    )


def test_a_long_list_is_cut_with_a_count(runtime: Runtime) -> None:
    book = Book()
    found = [
        Problem(f"job_failing/job_{number}", "now", f"job_{number} keeps failing.") for number in range(11)
    ]
    alerts.record(book, found, {"job_failing"}, eastern(1, 0))
    health.write(runtime.paths, DAY, OK, eastern(6, 30))

    lines = morning.build(runtime, book, HALF_PAST_SEVEN).text.splitlines()

    assert lines[0] == "11 things to look at." and len(lines) == 10
    assert lines[8:] == ["- job_7 keeps failing.", "and 3 more. `swish live status` lists them all."]
