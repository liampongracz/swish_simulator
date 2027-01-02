"""The watch job's checks: what each one finds, and what it leaves for the morning message."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from swish.collectors import plans
from swish.collectors.hosts import Host, HostState
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import odds
from swish.common import LANES, AlertSettings, HostSettings, Runtime, files, report_run
from swish.db import run_queue, visit
from swish.parsers import standing
from swish.parsers.standing import FailedFiles
from swish.scheduler import alerts, awake, lanes, morning, queue, watch
from swish.scheduler.alerts import Book, Problem
from tests.helpers import FakeClock
from tests.scheduler import run_helpers
from tests.scheduler.helpers import CHAIN, DAY, Commands, eastern, jobs_of, minute, runtime_with, with_keys
from tests.scheduler.run_helpers import EARLY, LATE, at

NOON = eastern(12, 0)
MINUTE = timedelta(minutes=1)
LAST_TIP = eastern(22, 0)
STATS, CDN, REPORTS, ODDS = "stats.nba.com", "cdn.nba.com", "ak-static.cms.nba.com", "api.the-odds-api.com"


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return with_keys(runtime_with(home, CHAIN))


def beat(runtime: Runtime, at: datetime, *names: str) -> None:
    runtime.paths.lanes.mkdir(parents=True, exist_ok=True)
    for lane in names or LANES:
        lanes._beat(runtime, lane, at, "worked")  # type: ignore[arg-type]


def host(
    runtime: Runtime, name: str, asked: datetime, failures: int = 0, stopped_until: datetime | None = None
) -> None:
    file = runtime.paths.host_state_file(name)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(HostState(asked, failures, stopped_until).to_json())


def watched(runtime: Runtime, book: Book, now: datetime) -> list[tuple[str, str]]:
    """One minute of the watch job. Returns each problem it found, as its key and level."""
    found, checked, broke = watch.look(runtime, now, book)
    assert not broke
    alerts.record(book, found, checked, now)
    return [(problem.key, problem.level) for problem in found]


def rules_of(runtime: Runtime) -> AlertSettings:
    return runtime.settings.jobs.alerts


def game_day(monkeypatch: pytest.MonkeyPatch, last_tip: datetime | None = LAST_TIP) -> None:
    monkeypatch.setattr(awake, "last_timed_pull", lambda runtime, now: last_tip)


def test_a_lane_that_cron_has_stopped_starting_is_found_after_five_minutes(runtime: Runtime) -> None:
    book = Book(watched_at=NOON - MINUTE)
    beat(runtime, NOON)
    beat(runtime, NOON - 5 * MINUTE, "bulk")
    assert watch.lane_stopped(runtime, NOON, book) == []

    (problem,) = watch.lane_stopped(runtime, NOON + MINUTE, book)
    assert (problem.key, problem.level) == ("lane_stopped/bulk", "now")
    assert problem.message.startswith("Cron hasn't started the bulk lane since 11:55 AM, while")
    # A lane that has never started here has no crontab line yet, which is the doctor's to say.
    runtime.paths.lane_heartbeat_file("run").unlink()
    assert [each.key for each in watch.lane_stopped(runtime, NOON + MINUTE, book)] == ["lane_stopped/bulk"]


def test_the_lanes_are_not_called_stopped_just_after_the_laptop_woke(runtime: Runtime) -> None:
    # Every lane last started at 1:00 AM, when the lid was closed. At 6:00 AM the react lane is the
    # first to start again.
    beat(runtime, eastern(1, 0))
    book = Book(watched_at=eastern(1, 0))
    alerts.record(book, [Problem("disk_low", "now", "The disk is low.")], {"disk_low"}, eastern(1, 0))

    found, checked, _ = watch.look(runtime, eastern(6, 0), book)
    assert "lane_stopped" not in checked and not [each for each in found if each.family == "lane_stopped"]
    alerts.record(book, found, checked, eastern(6, 0))

    # A minute later the other lanes have started too, and the check is back.
    beat(runtime, eastern(6, 0), "fetch", "react", "run")
    found, checked, _ = watch.look(runtime, eastern(6, 1), book)
    assert "lane_stopped" in checked
    assert [each.key for each in found if each.family == "lane_stopped"] == ["lane_stopped/bulk"]

    # The first time the watch ever runs, it says nothing about the lanes either.
    assert "lane_stopped" not in watch.look(runtime, eastern(6, 1), Book())[1]


def test_a_daily_job_that_gave_up_is_found_with_what_it_said_and_what_to_do(runtime: Runtime) -> None:
    clock = FakeClock(eastern(6, 0, 2))
    commands = Commands(clock)

    def collect(log: object) -> int:
        print("stats.nba.com gave no answer", file=log)  # type: ignore[call-overload]
        return 1

    commands.ends["collect"] = collect
    book = Book()
    found: list[tuple[str, str]] = []
    # The collect step fails at 6:00 AM and at each retry, 5, 15 and 60 minutes later.
    for minutes in range(82):
        clock.time = eastern(6, 0, 2) + minutes * MINUTE
        lanes.run_lane(runtime, clock, "bulk", runner=commands)
        found = watched(runtime, book, clock.now())
        if minutes < 80:
            assert found == [], minutes

    assert found == [(f"job_gave_up/morning_chain.collect/{DAY}", "now")]
    (alert,) = book.open_alerts()
    assert alert.message == (
        f"morning_chain.collect failed for {DAY} and is left until tomorrow morning. It said: "
        "stats.nba.com gave no answer To try it now: `uv run swish live run morning_chain.collect "
        f"--date {DAY}`."
    )
    assert (alert.job_name, alert.target) == ("morning_chain.collect", str(DAY))

    # Run by hand, it works, and the alert closes.
    commands.ends["collect"] = 0
    lanes.run_by_hand(runtime, clock, "morning_chain.collect", target=DAY, runner=commands)
    assert watched(runtime, book, clock.now() + MINUTE) == []
    assert book.open_alerts() == []


def test_a_job_due_every_minute_that_keeps_failing_is_found_after_fifteen_minutes(home: Path) -> None:
    runtime = runtime_with(
        home, jobs_of({"timed_pulls": minute("fetch", "pulls"), "load": minute("fetch", "load")})
    )
    clock = FakeClock(NOON)
    commands = Commands(clock)
    commands.ends["load"] = 1
    book = Book()
    for minutes in range(20):
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=2)
        lanes.run_lane(runtime, clock, "fetch", runner=commands)
        found = watched(runtime, book, clock.now())
        assert found == ([("job_failing/load", "now")] if minutes >= 15 else []), minutes
    assert book.open_alerts()[0].message == (
        "load has failed every time since 12:00 PM. It said: Its command ended with code 1 and printed "
        "nothing. `uv run swish live status` shows its runs."
    )

    # A minute that works leaves no line in the run log, so it shows as a gap. Three minutes of it
    # close the alert.
    commands.ends["load"] = 0
    for minutes, still in ((20, True), (22, True), (23, False)):
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=2)
        lanes.run_lane(runtime, clock, "fetch", runner=commands)
        assert bool(watched(runtime, book, clock.now())) is still, minutes


def test_an_open_alert_of_a_failing_job_goes_on_naming_the_time_it_began(home: Path) -> None:
    """An alert that changes is sent to the database, so one that changed each minute would be too."""
    runtime = runtime_with(home, jobs_of({"load": minute("fetch", "load")}))
    clock = FakeClock(NOON)
    commands = Commands(clock)
    commands.ends["load"] = 1
    book = Book()
    said = set()
    for minutes in range(150):
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=2)
        lanes.run_lane(runtime, clock, "fetch", runner=commands)
        if watched(runtime, book, clock.now()):
            said.add(book.open_alerts()[0].message)
    (message,) = said
    assert message.startswith("load has failed every time since 12:00 PM.")


def test_the_game_day_signal_without_a_network_is_not_a_problem_of_its_own(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signal fails with the pulls. It works again at once when the network is back, and leaves no
    line of that, so for three minutes it still looks as if it failed."""
    runtime = with_keys(runtime_with(home, jobs_of({"pulse": minute("fetch", "pulse")})))
    game_day(monkeypatch)
    clock = FakeClock(NOON)
    commands = Commands(clock)
    commands.ends["pulse"] = 1
    book = Book()
    host(runtime, REPORTS, NOON - MINUTE)
    levels = set()
    for minutes in range(40):
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=2)
        down = minutes < 30
        commands.ends["pulse"] = 1 if down else 0
        for name in (REPORTS, STATS):
            host(runtime, name, clock.now(), failures=minutes + 1 if down else 0)
        lanes.run_lane(runtime, clock, "fetch", runner=commands)
        levels |= {level for key, level in watched(runtime, book, clock.now()) if key == "job_failing/pulse"}
    assert levels == {"morning"}
    assert "job_failing/pulse" not in {alert.key for alert in book.open_alerts()}


def test_a_signal_that_fails_just_after_the_first_answer_is_still_part_of_the_outage(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A try that began without a network gives up some seconds after a source has answered again. With the
    same three minutes for both, the alert went to the phone for the one minute between their ends."""
    runtime = with_keys(runtime_with(home, jobs_of({"pulse": minute("fetch", "pulse")})))
    game_day(monkeypatch)
    clock = FakeClock(NOON)
    commands = Commands(clock)
    commands.takes["pulse"] = 5
    book = Book()
    host(runtime, REPORTS, NOON - MINUTE)
    found = {}
    for minutes in range(40):
        # Cron starts the watch a second or two later in some minutes than in others.
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=1 if minutes == 30 else 3)
        down = minutes < 30
        for name in (REPORTS, STATS):
            host(runtime, name, clock.now(), failures=minutes + 1 if down else 0)
        problems = dict(watched(runtime, book, clock.now()))
        found[minutes] = problems.get("job_failing/pulse")
        commands.ends["pulse"] = 1 if minutes <= 30 else 0
        lanes.run_lane(runtime, clock, "fetch", runner=commands)
    assert [found[minutes] for minutes in (30, 31, 32, 33, 34)] == ["morning"] * 4 + [None]
    assert "now" not in found.values()


def test_a_job_that_fails_now_and_then_is_not_called_failing(home: Path) -> None:
    runtime = runtime_with(home, jobs_of({"load": minute("fetch", "load")}))
    clock = FakeClock(NOON)
    commands = Commands(clock)
    book = Book()
    for minutes in range(60):
        # It fails for four minutes in every ten, which is never fifteen minutes on end.
        commands.ends["load"] = 1 if minutes % 10 < 4 else 0
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=2)
        lanes.run_lane(runtime, clock, "fetch", runner=commands)
        assert watched(runtime, book, clock.now()) == [], minutes


def test_two_hosts_that_failed_since_anything_answered_mean_no_network(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    book = Book()
    # The morning's work reached every host. Nothing has asked stats.nba.com since.
    host(runtime, STATS, eastern(6, 10))
    host(runtime, REPORTS, eastern(15, 45))
    host(runtime, ODDS, eastern(15, 45))
    assert watched(runtime, book, eastern(15, 46)) == []

    # One host that fails says nothing about the network.
    host(runtime, REPORTS, eastern(16, 0), failures=1)
    assert watched(runtime, book, eastern(16, 1)) == []

    # A second one does. The first of the two failed at 4:00 PM.
    host(runtime, ODDS, eastern(16, 1), failures=4)
    assert watched(runtime, book, eastern(16, 2)) == [("sources_unreachable", "morning")]
    (alert,) = book.open_alerts()
    assert alert.message.startswith("No source has answered since 4:00 PM, so nothing is being collected.")

    # On a game day it goes to the phone an hour after that, however often the hosts are asked again.
    host(runtime, REPORTS, eastern(16, 30), failures=2)
    host(runtime, ODDS, eastern(16, 30), failures=5)
    assert watched(runtime, book, eastern(16, 59)) == [("sources_unreachable", "morning")]
    assert watched(runtime, book, eastern(17, 0)) == [("sources_unreachable", "now")]
    assert book.open_alerts()[0].alert_id == 1


def test_a_minute_without_a_network_after_a_quiet_morning_is_not_an_hour(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    book = Book()
    # The morning's collect run ends at 6:10, and nothing is asked for until the first pulls of 9 AM.
    for name in (STATS, REPORTS, ODDS):
        host(runtime, name, eastern(6, 10))
    assert watched(runtime, book, eastern(6, 11)) == []
    host(runtime, REPORTS, eastern(9, 0, 2), failures=1)
    host(runtime, ODDS, eastern(9, 0, 5), failures=1)

    assert watched(runtime, book, eastern(9, 1)) == [("sources_unreachable", "morning")]
    host(runtime, ODDS, eastern(9, 1, 5))
    assert watched(runtime, book, eastern(9, 2)) == []
    assert book.open_alerts() == [] and alerts.waiting(book, eastern(9, 2), rules_of(runtime)) == []


def test_no_network_on_a_day_without_games_waits_for_the_morning_message(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch, last_tip=None)
    book = Book()
    host(runtime, REPORTS, NOON, failures=2)
    host(runtime, CDN, NOON, stopped_until=NOON + timedelta(hours=1))
    for hours in (0, 2, 9):
        found = watched(runtime, book, NOON + timedelta(hours=hours, minutes=1))
        assert found == [("sources_unreachable", "morning"), ("host_stopped/cdn.nba.com", "morning")]


def test_an_hour_without_a_network_is_told_once_when_it_is_over(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    rules = runtime.settings.jobs.alerts
    book = Book()
    host(runtime, CDN, eastern(15, 58))
    host(runtime, REPORTS, eastern(16, 0), failures=1)
    host(runtime, ODDS, eastern(16, 0), failures=4)
    watched(runtime, book, eastern(16, 1))
    assert watched(runtime, book, eastern(17, 0)) == [("sources_unreachable", "now")]
    # Nothing can be sent while it lasts, so the alert has not gone.
    (alert,) = book.open_alerts()
    assert alert.sent_at is None

    # At 5:05 PM the reports answer again. The alert stays open until the phone has been told.
    host(runtime, REPORTS, eastern(17, 5))
    assert watched(runtime, book, eastern(17, 6)) == [("sources_unreachable", "now")]
    said = (
        "No source answered from 4:00 PM to 5:06 PM, so the pulls due then were not made. The morning "
        "message lists what was missed, and the next morning's collect step buys the game lines back "
        "where it can."
    )
    (message,) = alerts.to_send(book, eastern(17, 6), rules)
    assert (message.title, message.text) == ("swish: sources unreachable", said)
    # A minute in which it couldn't be sent changes nothing in what it says.
    assert watched(runtime, book, eastern(17, 7)) == [("sources_unreachable", "now")]
    assert book.open_alerts()[0].message == said

    alerts.sent(book, message, eastern(17, 7))
    assert watched(runtime, book, eastern(17, 8)) == []
    assert book.open_alerts() == [] and book.alerts[0].send_count == 1


def labeled(*times: tuple[datetime, datetime]) -> list[PlannedPull]:
    """The labeled odds snapshots of a day's plan: when each is due, and when it can't be made any more."""
    return [
        PlannedPull(
            collector="odds",
            source=odds.SOURCE,
            endpoint=odds.GAME_LINES,
            slot_at=due_at,
            reason="scheduled",
            due_at=due_at,
            expires_at=expires_at,
            timed=True,
            labeled=True,
        )
        for due_at, expires_at in times
    ]


def test_a_snapshot_missed_after_the_network_came_back_is_an_alert_of_its_own(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    book = Book()
    # One snapshot is due as the network goes, and another once it has been back for a while.
    during, after = (eastern(16, 0), eastern(16, 10)), (eastern(17, 30), eastern(17, 40))
    plans.write_plan(runtime.paths, DAY, labeled(during, after), True, eastern(6))
    host(runtime, CDN, eastern(15, 58))
    assert watched(runtime, book, eastern(15, 59)) == []
    # The snapshot's own try is the first that fails, a moment after it was due.
    host(runtime, ODDS, eastern(16, 0, 3), failures=1)
    host(runtime, REPORTS, eastern(16, 0, 9), failures=1)
    watched(runtime, book, eastern(16, 1))
    first = ("snapshot_missed/2026-11-19/1", "morning")
    assert watched(runtime, book, eastern(17, 1)) == [("sources_unreachable", "now"), first]

    # It is back at 5:05 PM, and Pushover can't be reached until after the second snapshot was due.
    host(runtime, REPORTS, eastern(17, 5))
    assert watched(runtime, book, eastern(17, 6)) == [("sources_unreachable", "now"), first]
    (over, _) = book.open_alerts()
    began, ended = (datetime.fromisoformat(part) for part in (over.target or "").split("/"))
    assert (began, ended) == (eastern(16, 0, 3), eastern(17, 6))
    assert watched(runtime, book, eastern(17, 41)) == [
        ("sources_unreachable", "now"),
        first,
        ("snapshot_missed/2026-11-19/2", "now"),
    ]


def test_a_snapshot_missed_yesterday_is_in_this_mornings_message(runtime: Runtime) -> None:
    book = Book()
    plans.write_plan(runtime.paths, DAY, labeled((eastern(22, 50), eastern(23, 0))), True, eastern(6))
    found = [("snapshot_missed/2026-11-19/1", "now")]
    assert watched(runtime, book, eastern(23, 1)) == found

    # The next day begins at 6 AM with a plan of its own, and the message goes at 7:30.
    tomorrow = DAY + timedelta(days=1)
    later = [eastern(hour, minute, day=tomorrow) for hour, minute in ((5, 59), (6, 0), (7, 30), (7, 31))]
    assert watched(runtime, book, later[0]) == found
    due = (eastern(17, 0, day=tomorrow), eastern(17, 10, day=tomorrow))
    plans.write_plan(runtime.paths, tomorrow, labeled(due), True, later[1])
    assert watched(runtime, book, later[1]) == found
    message = morning.build(runtime, book, later[2])
    assert "- The labeled odds snapshot due at 10:50 PM was missed." in message.text

    book.morning_message_for = tomorrow
    assert watched(runtime, book, later[3]) == [] and book.open_alerts() == []


def test_a_short_time_without_a_network_is_not_told(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    book = Book()
    host(runtime, CDN, eastern(15, 58))
    host(runtime, REPORTS, eastern(16, 0), failures=1)
    host(runtime, ODDS, eastern(16, 0), failures=4)
    assert watched(runtime, book, eastern(16, 1)) == [("sources_unreachable", "morning")]
    host(runtime, ODDS, eastern(16, 30))
    assert watched(runtime, book, eastern(16, 31)) == []
    assert [alert.open for alert in book.alerts] == [False]


def test_without_pushover_nothing_is_owed_once_the_network_is_back(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with(home, CHAIN)
    game_day(monkeypatch)
    book = Book()
    host(runtime, REPORTS, eastern(16, 0), failures=1)
    host(runtime, ODDS, eastern(16, 0), failures=4)
    watched(runtime, book, eastern(16, 1))
    assert watched(runtime, book, eastern(17, 1)) == [("sources_unreachable", "now")]
    host(runtime, REPORTS, eastern(17, 5))
    assert watched(runtime, book, eastern(17, 6)) == []


def test_a_host_stopped_for_three_hours_is_found_and_the_time_without_a_network_is_not_counted(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch, last_tip=None)
    book = Book()
    host(runtime, REPORTS, eastern(9, 0))
    host(runtime, STATS, eastern(9, 0), stopped_until=eastern(10, 0))
    assert watched(runtime, book, eastern(9, 1)) == [("host_stopped/stats.nba.com", "log")]
    # The stop has ended, and nothing has asked the host since, so it has not been seen to work.
    assert watched(runtime, book, eastern(12, 0)) == [("host_stopped/stats.nba.com", "log")]
    assert watched(runtime, book, eastern(12, 1)) == [("host_stopped/stats.nba.com", "now")]
    assert book.open_alerts()[0].message.startswith("stats.nba.com has failed every request since 9:01 AM")

    # Asked again, it fails once more, which is still the same problem. Then it works.
    host(runtime, STATS, eastern(12, 30), failures=1, stopped_until=eastern(10, 0))
    assert watched(runtime, book, eastern(12, 31)) == [("host_stopped/stats.nba.com", "now")]
    host(runtime, STATS, eastern(12, 40), stopped_until=eastern(10, 0))
    assert watched(runtime, book, eastern(12, 41)) == []

    # A host that stops while nothing can be reached gets its three hours from when the network is back.
    book = Book()
    host(runtime, STATS, eastern(13, 0), stopped_until=eastern(14, 0))
    host(runtime, REPORTS, eastern(13, 0), failures=1)
    assert watched(runtime, book, eastern(13, 1)) == [
        ("sources_unreachable", "morning"),
        ("host_stopped/stats.nba.com", "morning"),
    ]
    host(runtime, REPORTS, eastern(15, 0))
    assert watched(runtime, book, eastern(15, 1)) == [("host_stopped/stats.nba.com", "log")]
    assert watched(runtime, book, eastern(18, 0)) == [("host_stopped/stats.nba.com", "log")]
    assert watched(runtime, book, eastern(18, 1)) == [("host_stopped/stats.nba.com", "now")]


def test_a_host_that_stopped_and_works_again_is_no_problem_when_one_request_fails_weeks_later(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch, last_tip=None)
    time = FakeClock(eastern(9, 0))
    rule = HostSettings(
        min_gap_seconds=1, max_gap_seconds=1, timeout_seconds=20, retry_after_seconds=[],
        stop_after_failures=3, stop_for_seconds=3600,
    )  # fmt: skip
    stats = Host(runtime.paths, STATS, rule, time)
    for _ in range(3):
        stats.failed()
    book = Book()
    assert watched(runtime, book, eastern(9, 1)) == [("host_stopped/stats.nba.com", "log")]
    stats.succeeded()
    assert watched(runtime, book, eastern(9, 2)) == []

    later = timedelta(days=20)
    time.advance(later.total_seconds())
    with stats.turn():
        pass
    stats.failed()
    assert watched(runtime, book, eastern(9, 3) + later) == []
    assert watched(runtime, book, eastern(12, 30) + later) == []


def test_a_short_time_without_a_network_does_not_start_a_hosts_three_hours_again(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch, last_tip=None)
    book = Book()
    host(runtime, REPORTS, eastern(9, 0))
    host(runtime, STATS, eastern(9, 0), stopped_until=eastern(10, 0))
    assert watched(runtime, book, eastern(9, 1)) == [("host_stopped/stats.nba.com", "log")]
    # After two hours and 49 minutes the network is gone for ten.
    host(runtime, STATS, eastern(11, 50), failures=1, stopped_until=eastern(10, 0))
    host(runtime, REPORTS, eastern(11, 50), failures=1)
    assert ("host_stopped/stats.nba.com", "morning") in watched(runtime, book, eastern(11, 51))
    host(runtime, REPORTS, eastern(12, 0))
    # Those ten are not counted, and all the others are.
    assert watched(runtime, book, eastern(12, 0)) == [("host_stopped/stats.nba.com", "log")]
    assert watched(runtime, book, eastern(12, 10)) == [("host_stopped/stats.nba.com", "log")]
    assert watched(runtime, book, eastern(12, 11)) == [("host_stopped/stats.nba.com", "now")]


def test_credits_under_the_reserve_and_a_full_disk_are_found(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book()
    assert watch.credits_low(runtime, NOON, book) == [] and watch.disk_low(runtime, NOON, book) == []

    reserve = runtime.settings.collectors.odds.reserve_credits
    counts = {"remaining": reserve - 1, "used": 17_000, "at": NOON.isoformat()}
    runtime.paths.odds_credits_file.write_text(json.dumps(counts))
    (low,) = watch.credits_low(runtime, NOON, book)
    assert (low.key, low.level) == ("credits_low", "now")
    assert low.message.startswith(f"The Odds API says {reserve - 1:,} credits remain, under the reserve of")
    runtime.paths.odds_credits_file.write_text(json.dumps(counts | {"remaining": reserve}))
    assert watch.credits_low(runtime, NOON, book) == []

    # Rounded to the nearest, 19.6 would be "20 GB, under the 20 GB".
    monkeypatch.setattr(files, "free_gb", lambda folder: 19.6)
    (full,) = watch.disk_low(runtime, NOON, book)
    assert (full.key, full.level, full.message) == (
        "disk_low",
        "now",
        "19 GB of disk is free, under the 20 GB the collectors and the database need.",
    )


def test_a_check_that_breaks_leaves_its_alerts_open_and_the_others_working(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = Book()
    alerts.record(
        book,
        [Problem("disk_low", "now", "The disk is low."), Problem("credits_low", "now", "Credits are low.")],
        {"disk_low", "credits_low"},
        NOON,
    )

    def broken(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
        raise OSError("the disk went away")

    monkeypatch.setitem(watch.CHECKS, "disk_low", broken)
    found, checked, broke = watch.look(runtime, NOON + MINUTE, book)
    alerts.record(book, found, checked, NOON + MINUTE)

    assert broke == ["The disk_low check broke: OSError: the disk went away"]
    assert "disk_low" not in checked and "credits_low" in checked
    assert [(alert.key, alert.open) for alert in book.alerts] == [("disk_low", True), ("credits_low", False)]


def test_a_file_a_parser_could_not_read_is_told_of_at_once_when_it_is_a_pregame_file(
    runtime: Runtime,
) -> None:
    book = Book(watched_at=NOON - MINUTE)
    # The parsers haven't written their list yet.
    assert watch.parse_failed(runtime, NOON, book) == []

    report = "archive/nba_injury/injury_report/2026-27/2026-11-19/report-1130AM_20261119T163004Z.pdf"
    standing.keep_failures(
        runtime.paths,
        [
            FailedFiles("box_scores", 2, "archive/nba_stats/boxscoresummaryv3/x.json", None),
            FailedFiles("injury_reports", 1, report, "The report's header isn't the seven columns."),
        ],
        NOON,
    )

    games, injuries = watch.parse_failed(runtime, NOON, book)
    assert (games.key, games.level) == ("parse_failed/box_scores", "morning")
    assert games.message == (
        "2 box_scores files fetched in the last day couldn't be read, so nothing of them is in the tables. "
        "The newest is archive/nba_stats/boxscoresummaryv3/x.json: no reason was kept"
    )
    assert (injuries.key, injuries.level) == ("parse_failed/injury_reports", "now")
    assert injuries.message == (
        "1 injury report fetched in the last day couldn't be read, so nothing of it is in the tables. "
        f"It is {report}: The report's header isn't the seven columns."
    )
    assert ("parse_failed/injury_reports", "now") in watched(runtime, book, NOON)

    # The afternoon copy of the transaction log is wanted for the evening.
    log = "archive/nba_stats/transactions/2026-27/2026-11-19/x.json"
    standing.keep_failures(runtime.paths, [FailedFiles("transactions", 2, log, "No rows.")], NOON)
    [moves] = watch.parse_failed(runtime, NOON, book)
    assert (moves.key, moves.level) == ("parse_failed/transactions", "now")
    assert moves.message.startswith(
        "2 copies of the transaction log fetched in the last day couldn't be read"
    )

    # Once the parsers' list no longer has it, the alert closes.
    standing.keep_failures(runtime.paths, [], NOON + MINUTE)
    assert watched(runtime, book, NOON + MINUTE) == []
    assert book.open_alerts() == []


def test_a_run_that_failed_its_pricing_checks_is_told_of_at_once_for_an_hour(home: Path) -> None:
    runtime = runtime_with(home, jobs_of({"price_odds": minute("react", "pricer", "update")}))
    clock = FakeClock(NOON)
    commands = Commands(clock)

    def failing(log: object) -> int:
        said = "1 snapshot read, 0 runs priced; failed the pricing checks: g_run (made up)"
        report_run(rows=12, message=said, partial=True)
        return 0

    commands.ends["pricer"] = failing
    book = Book()
    clock.time = NOON + timedelta(seconds=2)
    lanes.run_lane(runtime, clock, "react", runner=commands)
    assert watched(runtime, book, clock.now()) == [("pricing_failed/price_odds", "now")]
    assert "failed the pricing checks: g_run (made up)" in book.open_alerts()[0].message

    # The minutes after price the odds as they come; an hour on, the alert is closed.
    commands.ends["pricer"] = 0
    for minutes, still in ((30, True), (61, False)):
        clock.time = NOON + minutes * MINUTE + timedelta(seconds=2)
        lanes.run_lane(runtime, clock, "react", runner=commands)
        assert bool(watched(runtime, book, clock.now())) is still, minutes


def test_a_scored_run_missed_or_failed_is_told_of_at_once_and_a_news_run_in_the_morning(home: Path) -> None:
    runtime = run_helpers.game_day(home)
    book = Book(watched_at=at(10))
    assert watch.run_went_wrong(runtime, at(10), book) == []
    with visit(runtime.paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        queue.enqueue_scored(db, LATE, "morning", at(10), at(10), at(10))
        queue.enqueue_news(db, LATE, queue.LINEUPS, at(10))
        failed = queue.claim_next(db, at(10, 1))
        assert failed is not None
        why = "Run x fails the run checks: scoring"
        queue.finish(db, failed.request_id, queue.FAILED, at(10, 2), message=why)
        queue.expire_late_scored(db, at(10, 20), timedelta(minutes=15))
        news = queue.claim_next(db, at(10, 20))
        assert news is not None and news.kind == "news"
        queue.finish(db, news.request_id, queue.FAILED, at(10, 21), message="Its features couldn't be built.")
        queue.write_summary(runtime.paths, queue.summary(db, at(10, 21)))

    found = watch.run_went_wrong(runtime, at(10, 21), book)

    assert [(one.key, one.level, one.target) for one in found] == [
        ("run_went_wrong/1", "now", EARLY),
        ("run_went_wrong/2", "now", LATE),
        ("run_went_wrong/4", "morning", LATE),
    ]
    assert found[0].message == (
        f"The morning run of game {EARLY} failed. Run x fails the run checks: scoring "
        "`uv run swish live status` shows the queue, and the run lane's log has the rest."
    )
    assert found[1].message == (
        f"The morning run of game {LATE} was missed. Not started by 20 minutes after its cutoff, so it is "
        "left out of live scoring. It is left out of live scoring, and a news run shows what is current."
    )
    # They are still told of in the next morning's message. After that day the queue's file has them no
    # more, and the alerts close.
    for hours, count in ((21.5, 3), (25.5, 0)):
        then = at(10, 21) + timedelta(hours=hours)
        with visit(runtime.paths) as db:
            queue.write_summary(runtime.paths, queue.summary(db, then))
        assert len(watch.run_went_wrong(runtime, then, book)) == count


def test_a_what_if_run_that_failed_is_told_to_nobody_but_who_asked_for_it(home: Path) -> None:
    runtime = run_helpers.game_day(home)
    with visit(runtime.paths) as db:
        asked = run_queue.enqueue_what_if(db, EARLY, "run_1", at(10), [1], at(12))
        queue.finish(db, asked.request_id, queue.FAILED, at(12, 1), message="There is no live run run_1.")
        found = queue.summary(db, at(12, 2))
        queue.write_summary(runtime.paths, found)
    assert [one["kind"] for one in found["gone_wrong"]] == ["what_if"]
    assert watch.run_went_wrong(runtime, at(12, 2), Book(watched_at=at(12))) == []


def test_a_run_that_waits_too_long_to_start_is_told_of(home: Path) -> None:
    runtime = run_helpers.game_day(home)
    book = Book(watched_at=at(17))
    with visit(runtime.paths) as db:
        queue.enqueue_scored(db, EARLY, "afternoon", at(17), at(17, 1), at(17, 1))
        queue.enqueue_news(db, LATE, queue.LINEUPS, at(17, 1))
        queue.write_summary(runtime.paths, queue.summary(db, at(17, 3)))

    assert watch.queue_waiting(runtime, at(17, 6), book) == []
    (late,) = watch.queue_waiting(runtime, at(17, 7), book)
    assert (late.key, late.level) == ("queue_waiting", "now")
    assert late.message == (
        f"1 run has waited too long to start. The oldest is the afternoon run of game {EARLY}, due at "
        "5:01 PM. A scored run should start within 5 minutes and a news run within 15. The run lane is "
        "stopped or slow: `uv run swish live status` shows it."
    )
    # A news run goes behind the scored ones, and may wait longer.
    assert watch.queue_waiting(runtime, at(17, 16), book)[0].message.startswith("1 run has waited")
    assert watch.queue_waiting(runtime, at(17, 17), book)[0].message.startswith("2 runs have waited")
    assert "run_went_wrong" in watch.CHECKS and "queue_waiting" in watch.CHECKS
