"""The three sources asked at a set minute: when each is asked, for what, and what a good answer is."""

import gzip
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from swish.collectors import planner
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import (
    games,
    injuries,
    lineups,
    odds,
    referees,
    reference,
    schedule,
    transactions,
)
from tests.collectors.helpers import (
    DAILY,
    RAW,
    TIMED,
    eastern,
    injury_report,
    lineups_file,
    referee_page,
    schedule_file,
    two_games_a_day,
)
from tests.helpers import repo_paths

FRIDAY, MONDAY = date(2026, 11, 13), date(2026, 11, 16)
START, END = eastern(13, 6), eastern(14, 6)
SEVEN = eastern(13, 19)


def the_schedule(content: bytes | None = None) -> schedule.Schedule:
    return replace(schedule.read(content or schedule_file()), fetched_at=START)


def fridays_games(content: bytes | None = None) -> list[schedule.Game]:
    return [game for game in the_schedule(content).games if game.day == FRIDAY]


def by_kind(pulls: list[PlannedPull]) -> Counter[str]:
    return Counter(pull.collector for pull in pulls)


# Injury reports.


def test_a_day_has_an_injury_report_every_quarter_of_an_hour_each_asked_for_a_minute_late() -> None:
    pulls = injuries.planned(START, END, TIMED, [the_schedule()])

    assert len(pulls) == 96 and len({pull.key for pull in pulls}) == 96
    first, last = pulls[0], pulls[-1]
    assert (first.source, first.endpoint, first.timed) == ("nba_injury", "injury_report", True)
    assert (first.slot_at, first.due_at) == (START, START + timedelta(minutes=1))
    # While it isn't there it is asked for again 2, 5 and 10 minutes after its time, and never expires.
    assert first.retry_at == tuple(START + timedelta(minutes=minutes) for minutes in (2, 5, 10))
    assert first.expires_at is None
    assert (first.params, first.label, first.season) == ({"report": "06_00AM"}, "report-0600AM", "2026-27")
    # The day's last report is at 5:45 the next morning, and is filed under that morning's date.
    assert last.slot_at == END - timedelta(minutes=15)
    assert (last.game_date, last.params) == (date(2026, 11, 14), {"report": "05_45AM"})


def test_an_injury_report_is_asked_for_by_its_date_and_its_eastern_time() -> None:
    pulls = injuries.planned(START, END, TIMED, [the_schedule()])
    quarter_past_five = next(pull for pull in pulls if pull.slot_at == eastern(13, 17, 15))
    job = injuries.job_for_pull(quarter_past_five.model_copy(update={"pull_id": 7}))

    assert job.request.host == "ak-static.cms.nba.com"
    assert job.request.url == (
        "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-11-13_05_15PM.pdf"
    )
    assert (job.extension, job.only_if_changed, job.retry) == ("pdf", False, False)
    # The host answers 403 for a report it doesn't have.
    assert job.absent_statuses == {403, 404}
    assert injuries.stamp(eastern(13, 0, 0)) == "12_00AM"
    assert injuries.stamp(eastern(13, 12, 15)) == "12_15PM"


def test_report_times_follow_the_hours_that_really_pass_when_the_clocks_change() -> None:
    # Clocks go back on 1 November 2026: the collecting day of 31 October is 25 hours long.
    start, end = planner.day_start(date(2026, 10, 31), DAILY), planner.day_start(date(2026, 11, 1), DAILY)
    autumn = injuries.planned(start, end, TIMED, [])
    assert len(autumn) == 100 and len({pull.key for pull in autumn}) == 100
    assert Counter(pull.params["report"] for pull in autumn)["01_30AM"] == 2

    # Clocks go forward on 14 March 2027: the collecting day of 13 March is 23 hours long.
    start, end = planner.day_start(date(2027, 3, 13), DAILY), planner.day_start(date(2027, 3, 14), DAILY)
    spring = injuries.planned(start, end, TIMED, [])
    assert len(spring) == 92 and len({pull.slot_at for pull in spring}) == 92
    names = Counter(pull.params["report"] for pull in spring)
    assert names["02_30AM"] == 0 and names["01_45AM"] == names["03_00AM"] == 1
    assert spring[-1].params == {"report": "05_45AM"}


def test_an_injury_report_is_a_pdf_of_some_size() -> None:
    assert injuries.check(injury_report()) is None
    assert injuries.check(b"<html>Access Denied</html>") == "it is not a PDF"
    assert injuries.check(b"%PDF-1.7\n") == "it is only 9 bytes, too small to be a report"
    # A report cut short on its way still starts like a PDF and is of some size.
    assert injuries.check(injury_report()[:-20]) == "it stops before the end of the PDF"
    # Some bytes may follow the mark a PDF ends in.
    assert injuries.check(injury_report() + b"\r\n" * 20) is None


# The lineups file.


def test_the_lineups_file_is_polled_every_five_minutes_and_every_minute_before_a_tip() -> None:
    games = fridays_games(two_games_a_day())
    assert {game.tip_at for game in games} == {SEVEN}
    times = lineups.poll_times(FRIDAY, games, TIMED)

    # Every five minutes from 9 AM to the 7 PM tip is 121 polls. Every minute from 6:15 to 6:50 adds 28.
    assert (times[0], times[-1], len(times)) == (eastern(13, 9), SEVEN, 121 + 28)
    assert eastern(13, 6 + 12, 14) not in times and eastern(13, 6 + 12, 51) not in times
    assert all(eastern(13, 18, minute) in times for minute in range(15, 51))

    pulls = lineups.planned(FRIDAY, games, TIMED, "2026-27")
    assert len(pulls) == 149 and all(pull.timed and pull.due_at == pull.slot_at for pull in pulls)
    # A poll gives way to the next one, and the last has five minutes.
    assert [pull.expires_at for pull in pulls[:-1]] == [pull.due_at for pull in pulls[1:]]
    assert pulls[-1].expires_at == SEVEN + timedelta(minutes=5)
    assert (pulls[0].params, pulls[0].game_date, pulls[0].season) == ({"date": "20261113"}, FRIDAY, "2026-27")


def test_each_tip_of_the_day_gets_its_own_minute_by_minute_polls() -> None:
    games = fridays_games()
    tips = sorted({game.tip_at for game in games if game.tip_at is not None})
    assert len(tips) > 2
    times = lineups.poll_times(FRIDAY, games, TIMED)

    assert times[-1] == tips[-1]
    for tip in tips:
        assert all(tip - timedelta(minutes=minutes) in times for minutes in range(15, 46))
    # A day with no game, or with no tip time yet, has no polls.
    assert lineups.poll_times(MONDAY, [], TIMED) == []
    assert lineups.poll_times(FRIDAY, [replace(game, tip_at=None) for game in games], TIMED) == []


def test_the_lineups_file_is_asked_for_by_date_without_following_a_redirect() -> None:
    (pull, *_) = lineups.planned(FRIDAY, fridays_games(), TIMED, "2026-27")
    job = lineups.job_for_pull(pull.model_copy(update={"pull_id": 7}))

    assert job.request.host == "stats.nba.com"
    assert job.request.url == "https://stats.nba.com/js/data/leaders/00_daily_lineups_20261113.json"
    # stats.nba.com answers for a day it has no file for with a redirect that goes in a circle.
    assert not job.request.follow_redirects and {302, 404} <= job.absent_statuses
    assert (job.only_if_changed, job.retry, job.extension) == (True, False, "json")


def test_a_lineups_file_is_json_with_a_list_of_games() -> None:
    assert lineups.check(lineups_file()) is None
    assert lineups.check(b"<html>") == "it is not valid JSON"
    assert lineups.check(b"{}") == "it has no list of games"
    assert lineups.check(b"[]") == "it has no list of games"
    assert lineups.check(b'{"games": []}') is None
    without = "it lists a game without awayTeam, gameId, homeTeam"
    for game in ("null", '"0022600140"', '{"gameId": "0022600140", "homeTeam": {}}'):
        assert lineups.check(f'{{"games": [{game}]}}'.encode()) == without


# The referee page.


def test_the_referee_page_is_polled_hourly_from_the_morning_to_the_first_tip() -> None:
    games = fridays_games(two_games_a_day())
    pulls = referees.planned(FRIDAY, games, TIMED, "2026-27")

    assert [pull.slot_at for pull in pulls] == [eastern(13, hour, 45) for hour in range(8, 19)]
    assert all(pull.timed and pull.due_at == pull.slot_at for pull in pulls)
    assert [pull.expires_at for pull in pulls] == [*(pull.due_at for pull in pulls[1:]), SEVEN]
    # Until the day is posted, a poll is asked for again every ten minutes.
    assert {pull.retry_turned_down_seconds for pull in pulls} == {600}
    assert referees.planned(MONDAY, [], TIMED, "2026-27") == []

    job = referees.job_for_pull(pulls[0].model_copy(update={"pull_id": 7}))
    assert (job.request.host, job.request.url) == (
        "official.nba.com",
        "https://official.nba.com/referee-assignments/",
    )
    assert (job.extension, job.only_if_changed, job.retry) == ("html", True, False)


@pytest.mark.parametrize(
    "words",
    ["November 13, 2026", "Nov. 13, 2026", "NOVEMBER   13,\n2026", "11/13/2026", "2026-11-13", "13 Nov 2026"],
)
def test_a_referee_page_that_shows_the_day_is_good(words: str) -> None:
    assert referees.check(FRIDAY)(referee_page(words)) is None


def test_a_referee_page_still_showing_another_day_is_turned_down() -> None:
    check = referees.check(FRIDAY)
    reason = "it doesn't show November 13, 2026, so the day's assignments aren't posted"
    assert check(referee_page("November 12, 2026")) == reason
    assert check(referee_page("November 1, 2026")) == reason
    assert check(b"  \n") == "it is empty"
    # A single-digit day is found with or without its zero.
    assert referees.check(date(2026, 11, 1))(referee_page("November 1, 2026")) is None
    assert referees.check(date(2026, 11, 1))(referee_page("11/01/2026")) is None


# The day's plan.


def test_a_game_days_plan_holds_all_three_and_a_day_without_games_only_injury_reports() -> None:
    schedules = [the_schedule(two_games_a_day())]
    plain, _ = planner.wanted(FRIDAY, schedules, DAILY)
    pulls, _ = planner.wanted(FRIDAY, schedules, DAILY, TIMED)

    assert not any(pull.timed for pull in plain)
    timed = [pull for pull in pulls if pull.timed]
    assert [pull for pull in pulls if not pull.timed] == plain
    assert by_kind(timed) == {"injuries": 96, "referees": 11, "lineups": 149}
    assert len({pull.key for pull in pulls}) == len(pulls)

    quiet, _ = planner.wanted(MONDAY, schedules, DAILY, TIMED)
    assert by_kind([pull for pull in quiet if pull.timed]) == {"injuries": 96}


def test_a_date_belongs_to_the_season_whose_schedule_covers_it_or_else_to_the_calendars() -> None:
    assert schedule.season_of(FRIDAY, [the_schedule()]) == "2026-27"
    assert schedule.season_of(date(2027, 6, 30), []) == "2026-27"
    assert schedule.season_of(date(2027, 7, 1), []) == "2027-28"
    assert schedule.season_of(date(1999, 12, 31), [the_schedule()]) == "1999-00"
    assert datetime(2026, 11, 13, 11, tzinfo=UTC) == START


# What no check may trip over.


@pytest.mark.parametrize("content", [b"\x1f\x8b\x08\x00\x00", b'{"games": "\xff\xfe"}', b"", b"null", b"[1]"])
def test_an_answer_that_is_no_text_is_turned_down_by_every_check(content: bytes, home: Path) -> None:
    game = "0022600140"
    checks = [
        lineups.check,
        transactions.check,
        referees.check(FRIDAY),
        *(reference.check(endpoint, "2026-27", "1") for endpoint in reference.NAMES),
        *(file.check(game) for file in (*games.FILES, games.LIVE_BOX_SCORE)),
        schedule.job(repo_paths(home)).check,
        odds.check_lines,
        odds.check_props("0" * 32),
        injuries.check,
    ]
    for check in checks:
        reason = check(content)
        assert reason, check
        assert content not in (b"\x1f\x8b\x08\x00\x00", b"") or "codec" not in reason


def test_a_transaction_log_with_nothing_in_it_is_turned_down() -> None:
    assert transactions.check(b'{"NBA_Player_Movement": null}') == "it has no list of transactions"


def real_page(name: str) -> bytes:
    return gzip.decompress((RAW / "nba_officials" / f"referee_assignments_{name}.html.gz").read_bytes())


def test_the_page_of_before_nine_is_turned_down_though_it_has_the_days_date() -> None:
    day = date(2026, 12, 2)
    assert referees.check(day)(real_page("20261202")) is None
    reason = "it lists no officials for December 2, 2026 yet"
    assert referees.check(day)(real_page("20261202_before_posting")) == reason
    # The G League's crews are not the NBA's.
    assert referees.check(FRIDAY)(referee_page(official="")) == (
        "it lists no officials for November 13, 2026 yet"
    )


def test_a_page_that_is_something_else_is_turned_down_though_it_has_the_days_date() -> None:
    shell = b"<html><title>Just a moment</title><p>2026-11-13 14:02 Ray ID (#48)</p></html>"
    assert referees.check(FRIDAY)(shell) == "it has no section of NBA referee assignments"
    # A link in a menu isn't the section either.
    menu = b"<ul><li>NBA Referee Assignments</li><li>G League Referee Assignments</li></ul>"
    assert referees.check(FRIDAY)(menu + shell) is not None
    assert referees.check(FRIDAY)(menu + referee_page()) is None


def test_a_date_is_not_found_inside_another_one() -> None:
    second = date(2026, 1, 2)
    for words in ("11/2/2026", "January 12, 2026", "1/2/20261", "21/2/2026"):
        assert referees.check(second)(referee_page(words)) is not None, words
    for words in ("1/2/2026", "(01/02/2026)", "Friday, January 2, 2026"):
        assert referees.check(second)(referee_page(words)) is None, words
