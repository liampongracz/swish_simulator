"""The alert rules: one alert for one problem, no storms, quiet hours, and the copy in the database."""

from datetime import datetime, timedelta
from pathlib import Path

from swish.common import AlertSettings
from swish.db import migrate, visit
from swish.scheduler import alerts, queries
from swish.scheduler.alerts import Book, Problem
from tests.helpers import repo_paths
from tests.scheduler.helpers import eastern

RULES = AlertSettings()
NOON = eastern(12, 0)
MINUTE = timedelta(minutes=1)


def problem(key: str, level: alerts.Level = "now") -> Problem:
    return Problem(key, level, f"{key} is wrong.")


def send(book: Book, now: datetime) -> list[tuple[str, str]]:
    """Send what is due at this minute, as the watch job does. Returns each message's title and text."""
    messages = alerts.to_send(book, now, RULES)
    for message in messages:
        alerts.sent(book, message, now)
    return [(message.title, message.text) for message in messages]


def test_a_problem_opens_an_alert_and_closes_it_when_it_clears() -> None:
    book = Book()
    alerts.record(
        book, [problem("lane_stopped/bulk"), problem("disk_low")], {"lane_stopped", "disk_low"}, NOON
    )
    assert [(alert.alert_id, alert.key, alert.open) for alert in book.alerts] == [
        (1, "lane_stopped/bulk", True),
        (2, "disk_low", True),
    ]

    # A minute later the lane is back. The disk is still low, and its alert is the same one.
    alerts.record(book, [problem("disk_low")], {"lane_stopped", "disk_low"}, NOON + MINUTE)
    lane, disk = book.alerts
    assert (lane.closed_at, lane.last_seen_at) == (NOON + MINUTE, NOON)
    assert (disk.alert_id, disk.opened_at, disk.last_seen_at, disk.open) == (2, NOON, NOON + MINUTE, True)

    # The same problem later is a new alert.
    alerts.record(book, [problem("lane_stopped/bulk")], {"lane_stopped"}, NOON + 5 * MINUTE)
    assert [(alert.alert_id, alert.key, alert.open) for alert in book.alerts] == [
        (1, "lane_stopped/bulk", False),
        (2, "disk_low", True),
        (3, "lane_stopped/bulk", True),
    ]


def test_a_problem_found_twice_in_one_look_is_one_alert() -> None:
    book = Book()
    for minutes in range(2):
        found = [problem("run_went_wrong/7", "morning"), problem("run_went_wrong/7")]
        alerts.record(book, found, {"run_went_wrong"}, eastern(12, minutes))
        (alert,) = book.open_alerts()
        assert (alert.alert_id, alert.level) == (1, "now")


def test_an_alert_whose_check_did_not_run_is_left_open() -> None:
    book = Book()
    alerts.record(book, [problem("disk_low"), problem("credits_low")], {"disk_low", "credits_low"}, NOON)

    # The disk check broke this minute, so nothing is known about the disk.
    alerts.record(book, [], {"credits_low"}, NOON + MINUTE)

    assert [(alert.key, alert.open) for alert in book.alerts] == [("disk_low", True), ("credits_low", False)]


def test_an_open_alert_follows_its_problem_in_the_file_and_in_the_database(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    began, ended = "2026-11-19T16:00:00-05:00", "2026-11-19T17:06:00-05:00"
    with alerts.changing(paths) as book:
        alerts.record(book, [Problem("gone", "now", "Gone.", target=began)], {"gone"}, NOON)
    assert alerts.load(paths) == 1

    with alerts.changing(paths) as book:
        over = Problem("gone", "now", "Over.", job_name="timed_pulls", target=f"{began}/{ended}")
        alerts.record(book, [over], {"gone"}, NOON + MINUTE)
    assert alerts.load(paths) == 1

    (alert,) = alerts.read(paths).alerts
    assert (alert.message, alert.job_name, alert.target) == ("Over.", "timed_pulls", f"{began}/{ended}")
    with visit(paths) as db:
        rows = db.execute("SELECT message, job_name, target FROM ops.alerts").fetchall()
    assert rows == [("Over.", "timed_pulls", f"{began}/{ended}")]


def test_an_open_alert_goes_to_the_phone_once_and_again_a_day_later() -> None:
    book = Book()
    alerts.record(book, [problem("disk_low")], {"disk_low"}, NOON)
    assert send(book, NOON) == [("swish: disk low", "disk_low is wrong.")]

    # It stays open all day and is not sent again.
    for minutes in (1, 60, 600):
        alerts.record(book, [problem("disk_low")], {"disk_low"}, NOON + minutes * MINUTE)
        assert send(book, NOON + minutes * MINUTE) == []

    # A day later it is still open, so it goes once more.
    tomorrow = NOON + timedelta(days=1)
    alerts.record(book, [problem("disk_low")], {"disk_low"}, tomorrow)
    assert send(book, tomorrow) == [("swish: disk low", "disk_low is wrong.")]
    assert book.alerts[0].send_count == 2 and book.alerts[0].sent_at == tomorrow


def test_fifty_failures_at_once_send_three_messages() -> None:
    book = Book()
    found = [problem(f"snapshot_missed/2026-11-19/{number}") for number in range(1, 51)]
    alerts.record(book, found, {"snapshot_missed"}, NOON)

    messages = send(book, NOON)

    assert [title for title, _ in messages] == [
        "swish: snapshot missed, 2026-11-19, 1",
        "swish: snapshot missed, 2026-11-19, 2",
        "swish: 48 more problems",
    ]
    assert messages[2][1] == (
        "48 more problems are open. `swish live status` lists them all.\n"
        "- snapshot_missed/2026-11-19/3 is wrong.\n"
        "- snapshot_missed/2026-11-19/4 is wrong.\n"
        "- snapshot_missed/2026-11-19/5 is wrong.\n"
        "and 45 more."
    )
    # Every one of them counts as sent, so nothing more goes while they stay open.
    assert all(alert.send_count == 1 for alert in book.alerts)
    for minutes in (1, 30, 61, 300):
        alerts.record(book, found, {"snapshot_missed"}, NOON + minutes * MINUTE)
        assert send(book, NOON + minutes * MINUTE) == []


def test_no_more_than_three_messages_reach_the_phone_in_an_hour() -> None:
    book = Book()
    found: list[Problem] = []
    sent: list[int] = []
    # A new problem every ten minutes.
    for number in range(8):
        now = NOON + number * 10 * MINUTE
        found.append(problem(f"job_failing/job_{number}"))
        alerts.record(book, found, {"job_failing"}, now)
        sent.append(len(send(book, now)))

    # Three go in the first hour. The fourth to sixth wait until the hour has room, and then go as
    # two messages: one alone, and one that counts the rest.
    assert sent == [1, 1, 1, 0, 0, 0, 1, 1]
    assert sum(1 for alert in book.alerts if alert.send_count == 1) == 8


def test_nothing_is_sent_in_the_quiet_hours_and_what_is_open_waits_for_the_morning_message() -> None:
    assert not alerts.quiet(eastern(22, 59), RULES)
    assert alerts.quiet(eastern(23, 0), RULES) and alerts.quiet(eastern(3, 0), RULES)
    assert alerts.quiet(eastern(7, 29), RULES) and not alerts.quiet(eastern(7, 30), RULES)

    book = Book()
    night = eastern(23, 30) - timedelta(days=1)
    alerts.record(book, [problem("lane_stopped/bulk")], {"lane_stopped"}, night)
    assert send(book, night) == []
    assert send(book, eastern(7, 29)) == []

    # At 7:30 AM the quiet hours end, and the alert waits for the morning message to carry it.
    assert alerts.morning_message_owed(book, eastern(7, 30), RULES)
    assert send(book, eastern(7, 30)) == []
    message = alerts.Message("swish: Thu Nov 19", "1 thing to look at.", (1,))
    alerts.sent(book, message, eastern(7, 31), counts=False)
    book.morning_message_for = eastern(7, 31).date()

    # The morning message carried it, so it doesn't go again on its own, and a new problem goes at once.
    assert send(book, eastern(7, 32)) == []
    alerts.record(
        book,
        [problem("lane_stopped/bulk"), problem("disk_low")],
        {"lane_stopped", "disk_low"},
        eastern(7, 33),
    )
    assert send(book, eastern(7, 33)) == [("swish: disk low", "disk_low is wrong.")]


def test_alerts_stop_waiting_for_a_morning_message_that_never_comes() -> None:
    book = Book()
    alerts.record(book, [problem("disk_low")], {"disk_low"}, eastern(6, 0))

    assert send(book, eastern(8, 29)) == []
    assert send(book, eastern(8, 30)) == [("swish: disk low", "disk_low is wrong.")]


def test_only_the_top_level_goes_to_the_phone_on_its_own() -> None:
    book = Book()
    found = [problem("host_stopped/stats.nba.com", "log"), problem("sources_unreachable", "morning")]
    alerts.record(book, found, {"host_stopped", "sources_unreachable"}, NOON)
    assert send(book, NOON) == []

    # A problem that grows to the top level goes then, as the same alert.
    found = [problem("host_stopped/stats.nba.com", "now"), problem("sources_unreachable", "morning")]
    alerts.record(book, found, {"host_stopped", "sources_unreachable"}, NOON + 180 * MINUTE)
    assert [title for title, _ in send(book, NOON + 180 * MINUTE)] == ["swish: host stopped, stats.nba.com"]
    assert [alert.alert_id for alert in book.alerts] == [1, 2]


def test_the_file_is_kept_under_a_lock_and_loaded_into_the_database(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    assert alerts.read(paths) == Book() and alerts.load(paths) == 0

    with alerts.changing(paths) as book:
        alerts.record(book, [problem("disk_low"), problem("credits_low")], {"disk_low", "credits_low"}, NOON)
        for message in alerts.to_send(book, NOON, RULES):
            alerts.sent(book, message, NOON)
    assert not alerts.read(paths).loaded
    assert alerts.load(paths) == 2
    # Nothing has changed since, so the next load opens nothing.
    assert alerts.read(paths).loaded and alerts.load(paths) == 0
    # A minute in which the same problems are seen again changes nothing the database holds.
    with alerts.changing(paths) as book:
        alerts.record(book, [problem("disk_low"), problem("credits_low")], {"disk_low", "credits_low"}, NOON)
        book.answered_at = NOON
    assert alerts.read(paths).loaded and alerts.read(paths).answered_at == NOON

    with alerts.changing(paths) as book:
        alerts.record(book, [problem("credits_low")], {"disk_low", "credits_low"}, NOON + MINUTE)
    assert alerts.load(paths) == 2
    with visit(paths) as db:
        rows = db.execute(queries.ALERTS).fetchall()
    # alert_id, alert_key, level, job_name, target, message, opened_at, last_seen_at, closed_at, ...
    assert [(row[0], row[1], row[2], row[8] is None, row[10]) for row in rows] == [
        (1, "disk_low", "now", False, 1),
        (2, "credits_low", "now", True, 1),
    ]
    assert rows[0][8] == NOON + MINUTE and rows[1][9] == NOON

    # A closed alert leaves the file after a month. The database keeps its row.
    with alerts.changing(paths) as book:
        alerts.record(book, [problem("credits_low")], {"disk_low", "credits_low"}, NOON + timedelta(days=31))
    assert [alert.key for alert in alerts.read(paths).alerts] == ["credits_low"]
    alerts.load(paths)
    with visit(paths) as db:
        assert len(db.execute(queries.ALERTS).fetchall()) == 2


def test_a_file_that_cannot_be_read_is_an_empty_one(home: Path) -> None:
    paths = repo_paths(home)
    paths.alerts_file.parent.mkdir(parents=True)
    paths.alerts_file.write_text("{ not json")
    assert alerts.read(paths) == Book()
