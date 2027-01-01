"""The injury report backfill: a past day gets the reports a live day gets, nothing is fetched twice,
and a host that refuses isn't mistaken for a report that doesn't exist."""

import json
import os
from datetime import date, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, Companion, saved_on
from swish.cli import app
from swish.collectors import cli, daily, injury_backfill, timed
from swish.collectors.fetcher import Answer, Fetcher, NoAnswerError, Request
from swish.collectors.injury_backfill import Ended, Report, Where
from swish.collectors.sources import injuries, nba, schedule
from swish.common import SwishError, TimedSettings
from tests.collectors.helpers import (
    DAILY,
    SETTINGS,
    TIMED,
    SavedResponses,
    a_deploy_holds,
    another_backfill,
    eastern,
    two_games_a_day,
)
from tests.helpers import FakeClock, repo_paths

THURSDAY, FRIDAY, SATURDAY = date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 14)
# Five reports a day: 5:00, 5:15, 5:30, 5:45 and 6:00 PM.
EVENING = TIMED.model_copy(update={"injury_from": "17:00", "injury_to": "18:00"})
# The times of day the repository's own settings give.
DAYTIME = TIMED.model_copy(update={"injury_from": "09:00", "injury_to": "23:00"})
EVENING_NAMES = ["05_00PM", "05_15PM", "05_30PM", "05_45PM", "06_00PM"]


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


@pytest.fixture
def time() -> FakeClock:
    """The week after the saved schedule's games, so each of its days is over."""
    return FakeClock(eastern(20, 12))


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def fetch(
    home: Path,
    transport: SavedResponses,
    time: FakeClock,
    *,
    first: date = FRIDAY,
    last: date = FRIDAY,
    rules: TimedSettings = EVENING,
    dry_run: bool = False,
    recheck: bool = False,
) -> Report:
    """Run the backfill for some dates of the saved season. The requests it makes are the transport's
    only ones afterwards."""
    paths = repo_paths(home)
    fetch = fetcher(home, transport, time)
    if schedule.load(paths, "2026-27") is None:
        assert fetch.run([schedule.job(paths)])[0].done
    transport.requests.clear()
    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None
    return injury_backfill.run(
        paths, rules, DAILY, fetch, time, [loaded], first=first, last=last, dry_run=dry_run, recheck=recheck
    )


def saved(home: Path, day: date = FRIDAY) -> list[Companion]:
    return saved_on(repo_paths(home), nba.INJURY_SOURCE, injuries.ENDPOINT, "2026-27", day)


def names(transport: SavedResponses) -> list[str]:
    """The reports asked for, as the end of each address has them."""
    return [request.url.rsplit("Injury-Report_", 1)[1].removesuffix(".pdf") for request in transport.requests]


def log_lines(home: Path) -> list[dict[str, str]]:
    file = repo_paths(home).injury_backfill_log
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def where(report: Report) -> dict[str, int]:
    return dict(injury_backfill.totals(report.survey))


def results(report: Report) -> dict[str, int]:
    return {word: number for each in report.fetched for word, number in each.results.items() if number}


def test_a_day_from_the_hourly_years_has_a_report_an_hour_named_by_the_hour() -> None:
    pulls = injuries.past(date(2023, 11, 17), DAYTIME, "2023-24")
    assert [pull.params["report"] for pull in pulls] == (
        ["09AM", "10AM", "11AM", "12PM"] + [f"{hour:02d}PM" for hour in range(1, 12)]
    )
    five = pulls[8]
    assert (five.season, five.game_date, five.reason, five.label) == (
        "2023-24",
        date(2023, 11, 17),
        "backfill",
        "report-05PM",
    )
    assert five.slot_at == five.due_at and not five.timed
    job = injuries.job_for_pull(five)
    assert job.request.url == "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2023-11-17_05PM.pdf"
    assert job.pull.is_backfill and not job.retry


def test_the_names_carry_minutes_from_the_morning_the_nba_went_to_every_quarter_of_an_hour() -> None:
    before = injuries.past(date(2025, 12, 21), DAYTIME, "2025-26")
    switch = injuries.past(date(2025, 12, 22), DAYTIME, "2025-26")
    assert [pull.params["report"] for pull in before][-2:] == ["10PM", "11PM"] and len(before) == 15
    assert [pull.params["report"] for pull in switch][:3] == ["09_00AM", "09_15AM", "09_30AM"]
    assert switch[-1].params["report"] == "11_00PM" and len(switch) == 57
    # A day that starts before the switch and ends after it goes from one to the other.
    night = TIMED.model_copy(update={"injury_from": "07:00", "injury_to": "09:30"})
    assert [pull.params["report"] for pull in injuries.past(date(2025, 12, 22), night, "2025-26")] == [
        "07AM",
        "08AM",
        "09_00AM",
        "09_15AM",
        "09_30AM",
    ]


def test_a_live_day_plans_only_the_reports_between_the_two_times_of_day() -> None:
    start, end = eastern(13, 6), eastern(14, 6)
    pulls = injuries.planned(start, end, DAYTIME, [])
    assert len(pulls) == 57
    assert (pulls[0].params["report"], pulls[-1].params["report"]) == ("09_00AM", "11_00PM")
    assert {pull.game_date for pull in pulls} == {FRIDAY}
    assert len(injuries.planned(start, end, TIMED, [])) == 96


def test_a_dry_run_says_what_there_is_to_fetch_and_asks_for_nothing(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    report = fetch(home, transport, time, first=THURSDAY, last=SATURDAY, dry_run=True)

    assert [(work.day, len(work.asks)) for work in report.survey] == [
        (THURSDAY, 5),
        (FRIDAY, 5),
        (SATURDAY, 5),
    ]
    assert where(report) == {Where.TO_FETCH: 15}
    assert transport.requests == [] and report.fetched == [] and saved(home) == []


def test_a_past_day_gets_its_reports_marked_as_fetched_after_the_fact(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    report = fetch(home, transport, time)

    assert report.ended is None and results(report) == {Where.SAVED: 5}
    assert names(transport) == [f"2026-11-13_{name}" for name in EVENING_NAMES]
    files = saved(home)
    assert [file.params["report"] for file in files] == EVENING_NAMES
    quarter_past = files[1]
    assert quarter_past.is_backfill and quarter_past.reason == "backfill"
    assert quarter_past.slot_at == eastern(13, 17, 15)
    assert quarter_past.fetched_at > eastern(20, 12)
    # A second between two requests, as the host's rule has it.
    assert time.slept == [1.0] * 4
    assert log_lines(home) == []


def test_what_the_archive_holds_is_never_fetched_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time)
    again = fetch(home, transport, time)
    assert transport.requests == [] and again.fetched == [] and where(again) == {Where.SAVED: 5}

    # A file that was deleted is the one report fetched again.
    paths = repo_paths(home)
    gone = saved(home)[2]
    (paths.archive / gone.path).unlink()
    third = fetch(home, transport, time)
    assert where(third) == {Where.SAVED: 4, Where.TO_FETCH: 1}
    assert names(transport) == ["2026-11-13_05_30PM"] and len(saved(home)) == 5


def test_a_report_a_live_run_saved_counts_as_held(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    live = [
        pull
        for pull in injuries.planned(eastern(13, 6), eastern(14, 6), EVENING, [])
        if pull.params["report"] == "05_15PM"
    ]
    assert (
        fetcher(home, transport, time)
        .run([injuries.job_for_pull(live[0].model_copy(update={"pull_id": 1}))])[0]
        .done
    )

    report = fetch(home, transport, time)

    assert where(report) == {Where.SAVED: 1, Where.TO_FETCH: 4}
    assert "2026-11-13_05_15PM" not in names(transport) and len(names(transport)) == 4


def test_a_report_the_nba_does_not_have_is_written_down_and_not_asked_for_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.no_report = {"05_15PM"}

    report = fetch(home, transport, time)

    assert report.ended is None and results(report) == {Where.SAVED: 4, Where.NOT_THERE: 1}
    # It is asked for once more at the end of the day, and then the host is checked with Thursday's last.
    assert names(transport)[5:] == ["2026-11-13_05_15PM", "2026-11-12_06_00PM"]
    assert [(line["day"], line["report"]) for line in log_lines(home)] == [("2026-11-13", "05_15PM")]

    again = fetch(home, transport, time)
    assert transport.requests == [] and where(again) == {Where.SAVED: 4, Where.NOT_THERE: 1}


def test_a_whole_day_that_is_not_there_is_believed_once_a_saved_report_still_comes_back(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.no_report = {"2026-11-13"}

    report = fetch(home, transport, time, first=THURSDAY, last=SATURDAY)

    assert report.ended is None
    assert [(each.work.day, dict(each.results)) for each in report.fetched] == [
        (FRIDAY, {Where.NOT_THERE: 5}),
        (SATURDAY, {Where.SAVED: 5}),
    ]
    # After four of Friday's, Thursday's last report is asked for once more to see that the host still
    # serves it. And once again at the end of the day.
    friday = [f"2026-11-13_{name}" for name in EVENING_NAMES]
    thursday = "2026-11-12_06_00PM"
    assert names(transport)[:7] == [*friday[:4], thursday, friday[4], thursday]
    assert len(saved(home, THURSDAY)) == 5
    assert [line["day"] for line in log_lines(home)] == ["2026-11-13"] * 5
    again = fetch(home, transport, time, first=THURSDAY, last=SATURDAY)
    assert transport.requests == [] and where(again) == {Where.SAVED: 10, Where.NOT_THERE: 5}


def test_a_host_that_refuses_ends_the_run_and_nothing_is_written_down_as_not_there(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.reports_refused = True

    report = fetch(home, transport, time, first=THURSDAY, last=SATURDAY)

    assert (report.ended, report.ended_at) == (Ended.REFUSED, FRIDAY)
    assert report.problem is not None and "turning this computer away" in report.problem
    # Four of Friday's and the check. Saturday is never asked for.
    assert len(transport.requests) == 5
    assert log_lines(home) == []

    transport.reports_refused = False
    after = fetch(home, transport, time, first=THURSDAY, last=SATURDAY)
    assert after.ended is None and results(after) == {Where.SAVED: 5}
    assert len(saved(home, FRIDAY)) == 5 and len(saved(home, SATURDAY)) == 5


def refuse(transport: SavedResponses, *turns: range) -> None:
    """Have the host answer 403 to these of the requests to come, counted from 1, whatever is asked."""
    real, before = transport.get, len(transport.requests)

    def get(request: Request, timeout: float) -> Answer:
        answer = real(request, timeout)
        turn = len(transport.requests) - before
        return Answer(403, b"Access Denied") if any(turn in each for each in turns) else answer

    transport.get = get  # type: ignore[method-assign]


def test_a_host_that_starts_to_refuse_in_the_middle_of_a_day_poisons_nothing(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.requests.clear()
    # Nine reports of Friday come back, 9:00 to 11:00 AM, and then the host turns this computer away.
    refuse(transport, range(10, 1000))

    report = fetch(home, transport, time, rules=DAYTIME)

    assert (report.ended, report.ended_at) == (Ended.REFUSED, FRIDAY)
    assert results(report) == {Where.SAVED: 9, Where.NOT_THERE: 4}
    # It ends after the fourth 403 in a row and the check, not at the end of the day.
    assert len(transport.requests) == 14 and log_lines(home) == [] and len(saved(home)) == 9


def test_a_host_that_starts_to_refuse_after_reports_that_really_are_not_there_is_found_out_as_soon(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.requests.clear()
    # The NBA has none of Friday's first four reports. The fifth request is the check, which comes back,
    # and from the next one on the host turns this computer away.
    transport.no_report = {f"2026-11-13_09_{minute}AM" for minute in ("00", "15", "30", "45")}
    refuse(transport, range(6, 1000))

    report = fetch(home, transport, time, rules=DAYTIME)

    assert (report.ended, report.ended_at) == (Ended.REFUSED, FRIDAY)
    assert results(report) == {Where.NOT_THERE: 8}
    # Four more and a check, and not the other 53 reports of the day.
    assert len(transport.requests) == 10 and log_lines(home) == []


def test_a_host_that_refuses_for_a_moment_is_asked_again_at_the_end_of_the_day(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.requests.clear()
    refuse(transport, range(3, 6))

    report = fetch(home, transport, time, rules=DAYTIME)

    assert report.ended is None and results(report) == {Where.SAVED: 57}
    assert names(transport)[57:] == [f"2026-11-13_{name}" for name in ("09_30AM", "09_45AM", "10_00AM")]
    assert len(saved(home)) == 57 and log_lines(home) == []


def test_the_host_is_checked_with_reports_of_other_days_in_turn(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    monday, tuesday = date(2026, 11, 9), date(2026, 11, 10)
    fetch(home, transport, time, first=monday, last=tuesday)
    # The NBA has none of the next three days' reports, and no longer has Tuesday's.
    transport.no_report = {"2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"}

    report = fetch(home, transport, time, first=monday, last=FRIDAY)

    assert report.ended is None and len(log_lines(home)) == 15
    checks = [name for name in names(transport) if name.startswith(("2026-11-09", "2026-11-10"))]
    # A report that is gone is not taken for a refusal while the host still has another one.
    assert checks == ["2026-11-10_06_00PM", "2026-11-09_06_00PM"] * 6


def test_a_report_the_live_collectors_have_only_just_fetched_is_not_checked_by(
    home: Path, transport: SavedResponses
) -> None:
    thursday = FakeClock(eastern(13, 12))
    fetch(home, transport, thursday, first=THURSDAY, last=THURSDAY)
    transport.no_report = {"2026-11-11"}
    report = fetch(home, transport, thursday, first=date(2026, 11, 11), last=date(2026, 11, 11))
    assert report.fetched[0].unchecked and log_lines(home) == [] and len(transport.requests) == 5


def test_the_reports_written_down_as_not_there_can_be_asked_for_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    transport.no_report = {"2026-11-13"}
    fetch(home, transport, time)
    assert len(log_lines(home)) == 5
    # Three of them were there all along.
    transport.no_report = {"2026-11-13_05_00PM", "2026-11-13_06_00PM"}

    assert where(fetch(home, transport, time, dry_run=True)) == {Where.NOT_THERE: 5}
    assert where(fetch(home, transport, time, dry_run=True, recheck=True)) == {Where.TO_FETCH: 5}
    report = fetch(home, transport, time, recheck=True)

    assert results(report) == {Where.SAVED: 3, Where.NOT_THERE: 2} and len(saved(home)) == 3
    # The two are in the log already, and the three count as saved from now on.
    assert len(log_lines(home)) == 5
    after = fetch(home, transport, time)
    assert transport.requests == [] and where(after) == {Where.SAVED: 3, Where.NOT_THERE: 2}


def test_with_no_saved_report_to_check_by_a_day_that_is_not_there_is_asked_for_again_next_time(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    transport.no_report = {"2026-11-13"}

    report = fetch(home, transport, time)

    assert report.ended is None and report.fetched[0].unchecked
    assert log_lines(home) == [] and len(transport.requests) == 5
    assert len(fetch(home, transport, time).fetched[0].work.to_fetch) == 5


def test_five_requests_in_a_row_without_an_answer_end_the_run(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    transport.instead["injury_report"] = [NoAnswerError("the connection timed out")] * 6

    report = fetch(home, transport, time, last=SATURDAY)

    assert (report.ended, report.ended_at) == (Ended.FAILED, FRIDAY)
    assert results(report) == {"failed": 5} and len(transport.requests) == 5
    # Each failure but the last is followed by a longer wait.
    assert time.slept.count(5.0) == 4
    assert log_lines(home) == [] and saved(home) == []


def test_a_failure_now_and_then_is_left_for_the_next_run(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    transport.instead["injury_report"] = [NoAnswerError("the connection timed out")]

    report = fetch(home, transport, time)

    assert report.ended is None and results(report) == {"failed": 1, Where.SAVED: 4}
    assert len(transport.requests) == 5 and len(saved(home)) == 4
    after = fetch(home, transport, time)
    assert names(transport) == ["2026-11-13_05_00PM"] and results(after) == {Where.SAVED: 1}


def test_three_answers_in_a_row_that_are_not_reports_end_the_run(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    transport.instead["injury_report"] = [Answer(200, b"<html>Please wait</html>")] * 4

    report = fetch(home, transport, time, last=SATURDAY)

    assert (report.ended, report.ended_at, report.problem) == (Ended.TURNED_DOWN, FRIDAY, "it is not a PDF")
    assert results(report) == {"turned down": 3} and len(transport.requests) == 3
    assert saved(home) == []


def test_a_day_that_is_not_over_is_left_to_the_live_collectors(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    # It is noon on Friday the 20th. Thursday's collecting day ended at 6:00 this morning.
    report = fetch(home, transport, time, first=date(2026, 11, 19), last=date(2026, 11, 21), dry_run=True)

    assert [work.day for work in report.survey] == [date(2026, 11, 19)]
    assert report.left_to_live == [date(2026, 11, 20), date(2026, 11, 21)]


def test_a_season_runs_from_the_day_before_its_first_game_to_the_day_of_its_last(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    fetch(home, transport, time, dry_run=True)
    loaded = schedule.load(repo_paths(home), "2026-27")
    assert loaded is not None

    days = injury_backfill.season_days(loaded)

    assert (days[0], days[-1]) == (loaded.games[0].day - timedelta(days=1), loaded.games[-1].day)
    assert injury_backfill.season_days(loaded, FRIDAY, SATURDAY) == [FRIDAY, SATURDAY]
    assert injury_backfill.season_days(loaded, date(2027, 7, 1)) == []


# The command, which reads the repository's own settings: the reports from 9:00 AM to 11:00 PM.


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch, transport: SavedResponses, time: FakeClock) -> SavedResponses:
    """Saved responses in place of the network, and a clock that never really waits."""
    monkeypatch.setattr(cli, "new_transport", lambda: transport)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    return transport


def run(*arguments: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["collect", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


FRIDAY_ONLY = ("--from", "2026-11-13", "--to", "2026-11-13")


def test_the_command_names_the_seasons_whose_schedules_it_needs(home: Path, command: SavedResponses) -> None:
    run("schedule")
    command.requests.clear()

    output = run("backfill", "injuries", "--dry-run", code=1)

    assert "No schedule is saved here for 2021-22, 2022-23, 2023-24, 2024-25, 2025-26" in output
    assert "`swish collect schedule --season 2021-22` and `swish collect schedule --season 2022-23`" in output
    assert "2026-27" not in output and command.requests == []
    assert "No saved schedule covers those dates." in run(
        "backfill", "injuries", "--from", "2024-03-14", "--to", "2024-03-14", code=1
    )


def test_the_command_says_what_there_is_to_fetch_and_then_fetches_it(
    home: Path, command: SavedResponses
) -> None:
    run("schedule")
    command.requests.clear()

    dry = run("backfill", "injuries", "--season", "2026-27", "--dry-run")

    # From Sunday the 8th, the day before the first game, to Thursday the 19th: 12 days of 57 reports.
    assert "Injury report backfill: 2026-27, the reports from 09:00 to 23:00 Eastern. 12 days.\n" in dry
    assert "  2026-27    12 days     684 reports: 684 to fetch\n" in dry
    assert "  2026-11-20 to 2026-12-11 (22 days) left out: collected live, or not over yet.\n" in dry
    assert "To fetch: 684 reports, about 66 MB if each is there. With 1 seconds between requests" in dry
    assert dry.endswith("Dry run: nothing was fetched.\n") and command.requests == []

    output = run("backfill", "injuries", *FRIDAY_ONLY)

    assert "Injury report backfill: 2026-27, the reports from 09:00 to 23:00 Eastern. 1 day.\n" in output
    assert "[1/1] 2026-11-13  57 reports: 57 saved.\n" in output
    assert output.endswith("57 reports: 57 saved.\n")
    assert len(command.requests) == 57 and len(saved(home)) == 57

    command.requests.clear()
    again = run("backfill", "injuries", *FRIDAY_ONLY)
    assert "  2026-27      1 day      57 reports: 57 saved\n" in again
    assert again.endswith("Nothing is left to fetch.\nNothing to fetch.\n") and command.requests == []


def test_the_command_leaves_out_a_day_the_live_collectors_planned(
    home: Path, command: SavedResponses, time: FakeClock
) -> None:
    # A daily run on Friday morning writes that day's plan, with its injury reports in it.
    time.time = eastern(13, 6, 5)
    run("daily")
    time.time = eastern(20, 12)
    command.requests.clear()

    output = run("backfill", "injuries", "--from", "2026-11-12", "--to", "2026-11-13", "--dry-run")

    assert "  2026-27      1 day      57 reports: 57 to fetch\n" in output
    assert "2026-11-13 left out: collected live, or not over yet.\n" in output


def test_the_command_ends_with_an_error_when_the_host_refuses(home: Path, command: SavedResponses) -> None:
    run("schedule")
    run("backfill", "injuries", "--from", "2026-11-12", "--to", "2026-11-12", "--gap", "0")
    command.reports_refused = True
    command.requests.clear()

    output = run("backfill", "injuries", *FRIDAY_ONLY, "--gap", "0", code=1)

    assert (
        "Stopped at 2026-11-13: ak-static.cms.nba.com now says it doesn't have a report it served" in output
    )
    assert "Nothing of that day was written down as not there." in output
    assert len(command.requests) == 5 and saved(home) == []
    assert not repo_paths(home).injury_backfill_log.exists()


def test_the_command_makes_way_for_a_deploy_and_carries_on_after_it(
    home: Path, command: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("schedule")
    command.requests.clear()
    with monkeypatch.context() as deploying:
        a_deploy_holds(deploying, lambda: len(command.requests) >= 5)
        output = run("backfill", "injuries", *FRIDAY_ONLY, code=1)
    assert "A deploy is waiting to move the live copy, so this run ended early. What was fetched is" in output
    assert len(command.requests) == 5 and len(saved(home)) == 5
    assert "52 reports: 52 saved.\n" in run("backfill", "injuries", *FRIDAY_ONLY)


def test_the_command_asks_again_for_what_was_written_down_as_not_there(
    home: Path, command: SavedResponses
) -> None:
    run("schedule")
    run("backfill", "injuries", "--from", "2026-11-12", "--to", "2026-11-12", "--gap", "0")
    command.no_report = {"2026-11-13_09_"}
    # The four of nine in the morning and the four of nine in the evening.
    assert "8 not there" in run("backfill", "injuries", *FRIDAY_ONLY, "--gap", "0")
    command.no_report = set()

    assert run("backfill", "injuries", *FRIDAY_ONLY).endswith("Nothing to fetch.\n")
    dry = run("backfill", "injuries", *FRIDAY_ONLY, "--recheck-not-there", "--dry-run")
    assert "57 reports: 8 to fetch, 49 saved\n" in dry
    assert run("backfill", "injuries", *FRIDAY_ONLY, "--recheck-not-there").endswith("8 reports: 8 saved.\n")
    assert len(saved(home)) == 57


def test_a_live_day_on_which_the_host_turned_the_computer_away_can_be_fetched_later(
    home: Path, transport: SavedResponses
) -> None:
    paths, night = repo_paths(home), FakeClock(eastern(13, 6, 5))
    daily.run(paths, DAILY, fetcher(home, transport, night), night, timed=EVENING)
    transport.reports_refused = True
    night.time = eastern(13, 23, 30)
    timed.run(paths, DAILY, EVENING, fetcher(home, transport, night), night)
    assert saved(home) == []
    # While the day goes on it is the live collectors'.
    assert injury_backfill.left_to_live(paths, FRIDAY, DAILY, night.now())

    transport.reports_refused = False
    later = FakeClock(eastern(14, 9))
    report = fetch(home, transport, later)
    assert report.left_to_live == []
    assert names(transport) == [f"2026-11-13_{name}" for name in EVENING_NAMES]
    assert results(report) == {"saved": 5}


def test_a_live_day_keeps_its_reports_until_the_daily_run_has_asked_for_them(
    home: Path, transport: SavedResponses
) -> None:
    paths, morning = repo_paths(home), FakeClock(eastern(13, 6, 5))
    daily.run(paths, DAILY, fetcher(home, transport, morning), morning, timed=EVENING)
    # Nothing ran on Friday. The next daily run still asks for its reports.
    assert fetch(home, transport, FakeClock(eastern(14, 9))).left_to_live == [FRIDAY]


def test_a_second_backfill_of_the_reports_is_refused_and_a_dry_run_is_not(
    home: Path, command: SavedResponses
) -> None:
    run("schedule")
    command.requests.clear()
    with another_backfill(repo_paths(home), "injury"):
        output = run("backfill", "injuries", *FRIDAY_ONLY, "--gap", "0", code=1)
        assert "Another program is already running the injury backfill in test, and two at once" in output
        assert command.requests == []
        assert "57 to fetch" in run("backfill", "injuries", *FRIDAY_ONLY, "--dry-run")
        # Another kind of backfill isn't held up.
    with another_backfill(repo_paths(home), "odds"):
        assert "57 saved" in run("backfill", "injuries", *FRIDAY_ONLY, "--gap", "0")


def test_the_reports_written_down_as_not_there_are_all_on_the_drive(
    home: Path, transport: SavedResponses, time: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch(home, transport, time, first=THURSDAY, last=THURSDAY)
    # A drive that takes a hundred bytes at a time, as one that is nearly full may.
    real = os.write
    monkeypatch.setattr(os, "write", lambda handle, data: real(handle, bytes(data)[:100]))
    transport.no_report = {"2026-11-13"}
    fetch(home, transport, time, rules=DAYTIME)
    assert len(log_lines(home)) == 57
