"""The timed run: today's pulls that are due at this minute, fetched once and never waited for."""

import fcntl
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, companion_files, read_companion
from swish.collectors import daily, planner, plans, timed
from swish.collectors.fetcher import Answer, Fetcher, NoAnswerError, Result
from swish.collectors.planner import Status
from swish.collectors.timed import TimedReport
from swish.common import EASTERN
from tests.collectors.helpers import (
    DAILY,
    SETTINGS,
    TIMED,
    SavedResponses,
    changed,
    eastern,
    injury_report,
    lineups_file,
    referee_page,
    schedule_file,
    two_games_a_day,
)
from tests.helpers import FakeClock, repo_paths

THURSDAY, FRIDAY, SATURDAY = date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 14)
# Both of Friday's games tip off at 7 PM Eastern.
TIP = eastern(13, 19)


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def morning(home: Path, transport: SavedResponses, time: FakeClock) -> None:
    """The daily run, which fetches the schedule and writes the day's plan."""
    daily.run(repo_paths(home), DAILY, fetcher(home, transport, time), time, timed=TIMED)
    transport.requests.clear()


def run(home: Path, transport: SavedResponses, time: FakeClock, dry_run: bool = False) -> TimedReport:
    transport.requests.clear()
    return timed.run(repo_paths(home), DAILY, TIMED, fetcher(home, transport, time), time, dry_run=dry_run)


def kinds(report: TimedReport) -> dict[str, Counter[Status]]:
    """How many of each kind of timed pull stand where, after a run."""
    found: dict[str, Counter[Status]] = {}
    for pull in report.timed:
        found.setdefault(pull.collector, Counter())[report.after[pull.key].status] += 1
    return found


def saved_files(home: Path, endpoint: str) -> list[datetime]:
    """The minute in which each good copy of an endpoint was fetched, in order."""
    companions = [read_companion(file) for file in companion_files(repo_paths(home))]
    return sorted(
        each.fetched_at.replace(second=0, microsecond=0)
        for each in companions
        if each.endpoint == endpoint and not each.rejected
    )


# One run.


def test_a_run_fetches_what_is_due_now_and_nothing_else(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)

    # At 6:05 the 6:00 report is due. The 6:15 report, the polls and last night's games are not its work.
    report = run(home, transport, time)
    assert report.today == FRIDAY and not report.busy
    assert [pull.params for pull in report.due] == [{"report": "06_00AM"}]
    assert transport.asked() == ["injury_report"]
    assert [(pull.collector, outcome.result) for pull, outcome in report.ended] == [
        ("injuries", Result.SAVED)
    ]
    assert kinds(report)["injuries"] == {Status.DONE: 1, Status.PENDING: 95}
    assert report.next_at == eastern(13, 6, 16)
    assert report.polls_end_at == TIP + timedelta(minutes=5)

    # A second run in the same minute finds nothing due.
    again = run(home, transport, time)
    assert again.due == () and transport.requests == []


def test_a_run_with_no_plan_yet_plans_the_day_from_the_saved_schedule(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(12, 6, 5))
    morning(home, transport, time)
    # Friday's daily run hasn't happened yet when the first timed run of Friday starts.
    time.time = eastern(13, 9, 0)
    assert plans.read_plan(repo_paths(home), FRIDAY) is None

    report = run(home, transport, time)
    plan = plans.read_plan(repo_paths(home), FRIDAY)
    assert plan is not None and not plan.settled
    assert Counter(pull.collector for pull in report.timed) == {
        "injuries": 96,
        "referees": 11,
        "lineups": 149,
    }
    # The polls come first, since a late poll is lost, and then the reports from 6:00 to 8:45.
    assert transport.asked() == ["referee_assignments", "daily_lineups", *["injury_report"] * 12]
    assert kinds(report)["injuries"][Status.DONE] == 12

    # The daily run then adds its own pulls to the same plan, and leaves the timed ones alone.
    morning(home, transport, time)
    plan = plans.read_plan(repo_paths(home), FRIDAY)
    assert plan is not None and plan.settled and len(plan.pulls) == 33 + 256


def test_a_dry_run_fetches_and_writes_nothing(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(12, 6, 5))
    morning(home, transport, time)
    time.time = eastern(13, 9, 0)

    report = run(home, transport, time, dry_run=True)
    assert len(report.due) == 14 and report.ended == []
    assert transport.requests == [] and plans.read_plan(repo_paths(home), FRIDAY) is None


def test_a_report_that_is_not_up_yet_is_asked_for_at_two_five_and_ten_minutes(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)
    run(home, transport, time)
    transport.pages.pop("injury_report")
    transport.always.pop("injury_report", None)

    def not_there() -> None:
        transport.instead["injury_report"] = [Answer(403, b"AccessDenied")]

    asked: list[int] = []
    for minute in range(16, 31):
        time.time = eastern(13, 6, minute)
        not_there()
        report = run(home, transport, time)
        if transport.requests:
            asked.append(minute)
        transport.instead.clear()
    # A run every minute asks at one, two, five and ten minutes past the report's time, and then stops.
    assert asked == [16, 17, 20, 25]
    standing = report.after[next(pull.key for pull in report.timed if pull.params == {"report": "06_15AM"})]
    assert (standing.status, standing.attempts) == (Status.UNAVAILABLE, 4)
    assert standing.last_error == "ak-static.cms.nba.com has no such file (403)"
    # A report the host doesn't have is no mark against the host.
    assert not fetcher(home, transport, time).stopped()


def test_a_report_that_turns_up_at_the_second_try_is_saved(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 6, 1))
    morning(home, transport, time)
    transport.instead["injury_report"] = [Answer(403, b"")]
    first = run(home, transport, time)
    assert kinds(first)["injuries"] == {Status.FAILED: 1, Status.PENDING: 95}
    assert first.next_at == eastern(13, 6, 2)

    time.time = eastern(13, 6, 2)
    second = run(home, transport, time)
    assert kinds(second)["injuries"] == {Status.DONE: 1, Status.PENDING: 95}
    assert saved_files(home, "injury_report") == [eastern(13, 6, 2)]


def test_a_run_never_waits_for_a_stopped_host_and_leaves_its_pull_for_a_later_run(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)
    time.time = eastern(13, 9, 0)
    # stats.nba.com has failed three pulls in a row, so it is left alone for an hour.
    stats = fetcher(home, transport, time)._host("stats.nba.com")
    stats.failed(), stats.failed(), stats.failed()
    time.slept.clear()

    report = run(home, transport, time)
    assert [pull.collector for pull in report.left] == ["lineups"]
    assert "daily_lineups" not in transport.asked() and "referee_assignments" in transport.asked()
    assert max(time.slept, default=0) <= 2.0
    lineups = report.left[0]
    # Nothing was tried, so the poll is still due, and it is missed if the host stays stopped.
    assert report.after[lineups.key].status is Status.PENDING
    # The next run with something to do is the one for the 9:01 injury report, not one a moment later.
    assert report.next_at == eastern(13, 9, 1)
    time.time = eastern(13, 9, 5)
    assert run(home, transport, time).after[lineups.key].status is Status.MISSED


def test_the_referee_page_is_not_asked_before_its_hosts_ten_minutes_are_up(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)
    time.time = eastern(13, 8, 45)
    transport.pages["referee_assignments"] = referee_page("November 12, 2026")
    first = run(home, transport, time)
    assert transport.asked().count("referee_assignments") == 1
    # The page still shows Thursday, so the poll is turned down and asked for again in ten minutes.
    referee = next(pull for pull in first.timed if pull.collector == "referees")
    assert first.after[referee.key].status is Status.FAILED
    assert first.after[referee.key].next_try_at == eastern(13, 8, 55)

    # Delete the try, as if the poll were due again at once. Its host was asked seconds ago.
    paths = repo_paths(home)
    paths.attempts_file(FRIDAY).write_text(
        "".join(
            line
            for line in paths.attempts_file(FRIDAY).read_text().splitlines(keepends=True)
            if "referee" not in line and "aren't posted" not in line
        )
    )
    time.advance(30)
    time.slept.clear()
    report = run(home, transport, time)
    assert [pull.collector for pull in report.left] == ["referees"]
    assert "referee_assignments" not in transport.asked() and max(time.slept, default=0) <= 2.0
    # Once the ten minutes are up it is asked.
    time.time = eastern(13, 8, 56)
    transport.pages["referee_assignments"] = referee_page()
    report = run(home, transport, time)
    assert report.left == () and transport.asked().count("referee_assignments") == 1
    assert kinds(report)["referees"][Status.DONE] == 1


def test_only_one_timed_run_works_at_a_time(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)
    paths = repo_paths(home)
    with paths.timed_run_lock_file.open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        report = run(home, transport, time)
        assert report.busy and report.due == () and transport.requests == []
    assert not run(home, transport, time).busy


def test_a_dry_run_looks_beside_a_run_that_works_and_never_keeps_one_from_starting(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9, 0))
    morning(home, transport, time)
    paths = repo_paths(home)
    assert len(run(home, transport, time, dry_run=True).due) == 14
    assert not paths.timed_run_lock_file.exists()
    with paths.timed_run_lock_file.open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        report = run(home, transport, time, dry_run=True)
    assert not report.busy and len(report.due) == 14 and transport.requests == []


def test_a_request_that_fails_is_not_tried_again_within_the_run(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9, 0))
    morning(home, transport, time)
    transport.instead["daily_lineups"] = [NoAnswerError("timed out")]
    started = time.now()
    report = run(home, transport, time)

    lineups = next(pull for pull in report.timed if pull.collector == "lineups")
    assert report.after[lineups.key].status is Status.FAILED
    assert transport.asked().count("daily_lineups") == 1
    assert time.now() - started < timedelta(seconds=60)
    # It is still due, and is tried again within half a minute, not at once.
    assert report.next_at is not None
    assert time.now() < report.next_at <= time.now() + timedelta(seconds=30)
    # A run a minute later, still inside the poll's five minutes, makes it good.
    time.time = eastern(13, 9, 1)
    report = run(home, transport, time)
    assert report.after[lineups.key].status is Status.DONE


# A whole game day.


def a_watched_day(home: Path, transport: SavedResponses, time: FakeClock) -> list[TimedReport]:
    """Friday from 6:05 AM: the daily run, then a watch in which the day's pages change as they would."""
    morning(home, transport, time)
    transport.pages["referee_assignments"] = referee_page("November 12, 2026")
    confirmed = changed(lineups_file(), lambda whole: whole.update(confirmed=True))

    def as_the_day_goes(report: TimedReport) -> None:
        now = time.now()
        if now >= eastern(13, 9, 10):
            transport.pages["referee_assignments"] = referee_page("November 13, 2026")
        if now >= eastern(13, 18, 31):
            transport.pages["daily_lineups"] = confirmed
        # Each report differs from the last, as a real one does.
        transport.pages["injury_report"] = injury_report(f"as of {now:%H:%M}")

    return timed.watch(
        repo_paths(home), DAILY, TIMED, fetcher(home, transport, time), time, on_run=as_the_day_goes
    )


def test_a_full_game_day_is_captured_with_no_missed_pull_and_unchanged_pages_are_not_saved_twice(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    runs = a_watched_day(home, transport, time)
    last = runs[-1]

    # The watch ends when the last poll runs out, five minutes after the last tip.
    assert TIP + timedelta(minutes=5) <= time.now() < TIP + timedelta(minutes=7)
    found = kinds(last)
    # No poll was missed, and none was lost to a host that wasn't ready.
    assert all(Status.MISSED not in counts for counts in found.values())
    assert sum(len(each.left) for each in runs) == 0

    # The lineups file was asked for 149 times and saved twice: once at 9:00, once when it changed.
    assert found["lineups"] == {Status.DONE: 2, Status.UNCHANGED: 147}
    assert saved_files(home, "daily_lineups") == [eastern(13, 9, 0), eastern(13, 18, 32)]
    # The referee page was saved once it showed Friday, and was the same at each hourly poll after.
    assert found["referees"] == {Status.DONE: 1, Status.UNCHANGED: 10}
    (posted,) = saved_files(home, "referee_assignments")
    assert eastern(13, 9, 10) <= posted <= eastern(13, 9, 21)
    # Every report up to the end of the watch was saved, each a minute after its time.
    reports = saved_files(home, "injury_report")
    assert len(reports) == found["injuries"][Status.DONE] == 53
    assert reports[0] == eastern(13, 6, 5) and reports[-1] == eastern(13, 19, 1)
    assert all(at.minute % 15 == 1 for at in reports[1:])
    assert len(set(reports)) == 53
    assert found["injuries"][Status.PENDING] == 96 - 53

    # Nothing was fetched that wasn't kept or found unchanged, and no request was repeated in a hurry.
    outcomes = Counter(outcome.result for each in runs for _, outcome in each.ended)
    assert outcomes[Result.SAVED] == 2 + 1 + 53 and outcomes[Result.UNCHANGED] == 147 + 10
    assert outcomes[Result.REJECTED] == sum(outcomes.values()) - 56 - 157 <= 4


def test_the_next_mornings_daily_run_fetches_the_reports_of_the_night_and_completes_the_day(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    a_watched_day(home, transport, time)
    time.time = eastern(14, 6, 5)
    paths = repo_paths(home)
    transport.requests.clear()
    report = daily.run(paths, DAILY, fetcher(home, transport, time), time, timed=TIMED)

    # Friday's 43 reports from 7:15 PM on are still on the NBA's server, and are fetched now.
    assert transport.asked().count("injury_report") == 43
    # Saturday's own timed pulls are left to the timed run, though its 6:00 report is already due.
    assert "daily_lineups" not in transport.asked() and "referee_assignments" not in transport.asked()
    assert report.complete == [FRIDAY]
    friday = plans.read_plan(paths, FRIDAY)
    assert friday is not None and friday.complete
    standings = planner.standings(paths, friday, DAILY, time.now())
    assert Counter(each.status for each in standings.values()) == {
        Status.DONE: 33 + 96 + 2 + 1,
        Status.UNCHANGED: 147 + 10,
    }


def test_a_day_nothing_ran_on_has_its_polls_missed_and_its_reports_caught_up(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(12, 6, 5))
    morning(home, transport, time)
    # Nothing runs on Friday. Saturday morning's daily run plans it after the fact.
    time.time = eastern(14, 6, 5)
    paths = repo_paths(home)
    daily.run(paths, DAILY, fetcher(home, transport, time), time, timed=TIMED)

    friday = plans.read_plan(paths, FRIDAY)
    assert friday is not None and friday.complete
    standings = planner.standings(paths, friday, DAILY, time.now())
    by_kind: dict[str, Counter[Status]] = {}
    for pull in friday.pulls:
        by_kind.setdefault(pull.collector, Counter())[standings[pull.key].status] += 1
    assert by_kind["injuries"] == {Status.DONE: 96}
    # A page that is overwritten can't be fetched afterwards. The plan says so, pull by pull.
    assert by_kind["lineups"] == {Status.MISSED: 149}
    assert by_kind["referees"] == {Status.MISSED: 11}
    assert saved_files(home, "daily_lineups") == []


def test_a_watch_on_a_day_without_games_fetches_reports_until_the_collecting_day_ends(
    home: Path, transport: SavedResponses
) -> None:
    # Monday 16 November has no games.
    time = FakeClock(eastern(16, 6, 5))
    morning(home, transport, time)
    started: list[datetime] = []
    runs = timed.watch(
        repo_paths(home),
        DAILY,
        TIMED,
        fetcher(home, transport, time),
        time,
        on_start=lambda report, until: started.append(until),
    )

    assert started == [eastern(17, 6, 0)]
    assert runs[0].polls_end_at is None
    assert Counter(pull.collector for pull in runs[-1].timed) == {"injuries": 96}
    # The last report of the day, 5:45 AM, is due at 5:46. The watch ends at 6:00 with all 96 saved.
    assert kinds(runs[-1])["injuries"] == {Status.DONE: 96}
    assert eastern(17, 6, 0) <= time.now() < eastern(17, 6, 2)
    # It slept between reports and did not spin: about one run for each report.
    assert len(runs) <= 100


@pytest.mark.parametrize(
    ("saturday", "reports"), [(date(2026, 10, 31), 100), (date(2027, 3, 13), 92)], ids=["back", "forward"]
)
def test_a_watch_over_the_night_the_clocks_change_ends_at_six_with_every_report(
    home: Path, transport: SavedResponses, saturday: date, reports: int
) -> None:
    def no_games(whole: dict[str, Any]) -> None:
        whole["leagueSchedule"]["gameDates"] = [
            each
            for each in whole["leagueSchedule"]["gameDates"]
            if not each["gameDate"].startswith(f"{saturday:%m/%d/%Y}")
        ]

    transport.schedule = changed(schedule_file(), no_games)
    end = datetime(saturday.year, saturday.month, saturday.day, 6, tzinfo=EASTERN) + timedelta(days=1)
    time = FakeClock(end - timedelta(days=1) + timedelta(minutes=5))
    morning(home, transport, time)
    started: list[datetime] = []
    runs = timed.watch(
        repo_paths(home),
        DAILY,
        TIMED,
        fetcher(home, transport, time),
        time,
        on_start=lambda report, until: started.append(until),
    )
    assert started == [end]
    assert kinds(runs[-1]) == {"injuries": Counter({Status.DONE: reports})}
    assert end <= time.now() < end + timedelta(minutes=2)


def test_a_watch_does_not_spin_while_a_page_keeps_failing(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)
    time.time = eastern(13, 18, 40)
    # From 6:40 PM the referee page's host refuses every request.
    transport.instead["referee_assignments"] = [Answer(403, b"Access Denied")] * 50
    runs = timed.watch(repo_paths(home), DAILY, TIMED, fetcher(home, transport, time), time)

    # The 6:45 poll is asked once, and again only when its host's ten minutes are up.
    asked = [each for each in runs if any(pull.collector == "referees" for pull, _ in each.ended)]
    assert len(asked) == 2
    # The ten polls from before the watch started were never made, and this one never got an answer.
    assert kinds(runs[-1])["referees"] == {Status.MISSED: 11}
    # About one run a minute while the lineups file is polled every minute, and no more.
    assert len(runs) <= 40
