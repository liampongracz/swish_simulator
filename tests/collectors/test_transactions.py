"""The transactions collector: the request and its check, the two pulls in a game day's plan, and the
afternoon copy that is saved only when the log has changed."""

import json
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from swish.archive import Archive, companion_files, read_companion
from swish.collectors import daily, planner, plans, timed
from swish.collectors.fetcher import Fetcher
from swish.collectors.planner import Status
from swish.collectors.sources import schedule, transactions
from tests.collectors.helpers import (
    DAILY,
    REFERENCE,
    SETTINGS,
    TIMED,
    SavedResponses,
    eastern,
    endpoint_of,
    transaction_log,
    two_games_a_day,
)
from tests.helpers import FakeClock, repo_paths

FRIDAY = date(2026, 11, 13)


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def logs(home: Path) -> list[str]:
    """The paths of the saved logs, oldest first."""
    found = [read_companion(file) for file in companion_files(repo_paths(home))]
    return sorted(each.path for each in found if each.endpoint == transactions.ENDPOINT and not each.rejected)


# The request and the check.


def test_the_log_is_asked_for_from_stats_nba_com_as_the_lineups_file_is() -> None:
    start = eastern(13, 6)
    morning, afternoon = transactions.planned(
        FRIDAY, start, start + timedelta(days=1), REFERENCE, "2026-27", True
    )
    job = transactions.job_for_pull(morning)
    assert job.request.url == "https://stats.nba.com/js/data/playermovement/NBA_Player_Movement.json"
    assert job.request.host == "stats.nba.com" and not job.request.follow_redirects
    assert job.request.headers["Referer"] == "https://www.nba.com/"
    # A copy the same as the day's last one is not saved again.
    assert job.only_if_changed and job.retry
    assert (job.pull.source, job.pull.endpoint, job.pull.label) == (
        "nba_transactions",
        "player_movement",
        None,
    )
    # The afternoon pull is made at its minute, and a failure is left to the next timed run.
    assert not transactions.job_for_pull(afternoon).retry


def test_a_whole_log_passes_its_check_and_a_short_or_broken_one_is_turned_down() -> None:
    assert transactions.check(transaction_log()) is None
    assert transactions.check(transaction_log(rows=120)) == (
        "it lists 120 transactions, and a whole log has 5,000 or more"
    )
    assert transactions.check(b"<html>Access Denied</html>") == "it is not valid JSON"
    assert transactions.check(b'{"rows": []}') == "it has no list of transactions"
    whole = json.loads(transaction_log())
    del whole["NBA_Player_Movement"]["rows"][7]["PLAYER_ID"]
    assert transactions.check(json.dumps(whole).encode()) == "a transaction has no PLAYER_ID"


# The day's plan.


def test_a_game_day_has_the_log_at_its_start_and_again_at_half_past_four() -> None:
    start = eastern(13, 6)
    end = start + timedelta(days=1)
    morning, afternoon = transactions.planned(FRIDAY, start, end, REFERENCE, "2026-27", True)
    assert (morning.slot_at, morning.due_at, morning.expires_at, morning.timed) == (start, start, end, False)
    assert (morning.season, morning.game_date, morning.collector) == ("2026-27", FRIDAY, "transactions")
    # Half an hour to be made, before the 5:00 PM cutoff.
    assert (afternoon.slot_at, afternoon.not_before, afternoon.expires_at, afternoon.timed) == (
        eastern(13, 16, 30),
        eastern(13, 16, 30),
        eastern(13, 17),
        True,
    )
    assert morning.key != afternoon.key
    assert transactions.planned(FRIDAY, start, end, REFERENCE, "2026-27", False) == [morning]


def test_a_day_without_games_or_a_day_that_is_over_gets_no_afternoon_pull(home: Path) -> None:
    paths = repo_paths(home)
    quiet = planner.plan_day(
        paths, FRIDAY, [], DAILY, eastern(13, 6, 5), write=False, timed=TIMED, reference_rules=REFERENCE
    )
    mine = [pull for pull in quiet.pulls if pull.collector == transactions.COLLECTOR]
    assert [(pull.slot_at, pull.timed) for pull in mine] == [(eastern(13, 6), False)]

    # So does a day whose only games are postponed.
    off = replace(
        schedule.read(two_games_a_day()),
        games=tuple(
            replace(game, tip_at=None, postponed=True) if game.day == FRIDAY else game
            for game in schedule.read(two_games_a_day()).games
        ),
    )
    called_off = planner.plan_day(
        paths, FRIDAY, [off], DAILY, eastern(13, 6, 5), write=False, timed=TIMED, reference_rules=REFERENCE
    )
    timed_ones = {pull.collector for pull in called_off.pulls if pull.timed}
    assert timed_ones == {"injuries"}

    # Without the timed rules, the pulls made at a set minute are not planned.
    games = [schedule.read(two_games_a_day())]
    untimed = planner.plan_day(
        paths, FRIDAY, games, DAILY, eastern(13, 6, 5), write=False, reference_rules=REFERENCE
    )
    assert sum(pull.collector == transactions.COLLECTOR for pull in untimed.pulls) == 1

    # A day that is over gets none: the log can't be fetched as it stood then.
    late = planner.plan_day(
        paths, FRIDAY, games, DAILY, eastern(15, 6, 5), write=False, timed=TIMED, reference_rules=REFERENCE
    )
    assert not any(pull.collector == transactions.COLLECTOR for pull in late.pulls)


# Through a day.


def test_the_morning_log_is_saved_and_the_afternoon_one_only_if_it_changed(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    transport.requests.clear()
    daily.run(
        repo_paths(home), DAILY, fetcher(home, transport, time), time, timed=TIMED, reference_rules=REFERENCE
    )
    assert Counter(endpoint_of(request) for request in transport.requests)["player_movement"] == 1
    [morning] = logs(home)
    assert morning.startswith("nba_transactions/player_movement/2026-27/2026-11-13/player_movement_20261113T")

    def at(hour: int, minute: int) -> timed.TimedReport:
        time.time = eastern(13, hour, minute)
        transport.requests.clear()
        return timed.run(repo_paths(home), DAILY, TIMED, fetcher(home, transport, time), time)

    # Nothing moved during the day, so the afternoon copy is the morning's and isn't saved again.
    report = at(16, 30)
    assert "player_movement" in [endpoint_of(request) for request in transport.requests]
    assert logs(home) == [morning]
    plan = plans.read_plan(repo_paths(home), FRIDAY)
    assert plan is not None
    where = planner.standings(repo_paths(home), plan, DAILY, time.now())
    mine = [where[pull.key].status for pull in plan.pulls if pull.collector == transactions.COLLECTOR]
    assert mine == [Status.DONE, Status.UNCHANGED] and report.today == FRIDAY


def test_a_move_made_during_the_day_is_in_the_afternoon_copy(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 6, 5))
    daily.run(
        repo_paths(home), DAILY, fetcher(home, transport, time), time, timed=TIMED, reference_rules=REFERENCE
    )
    transport.pages["player_movement"] = transaction_log(rows=5201, newest="2026-11-13")
    time.time = eastern(13, 16, 41)
    timed.run(repo_paths(home), DAILY, TIMED, fetcher(home, transport, time), time)
    assert len(logs(home)) == 2

    # Past five o'clock the afternoon pull is missed, and the next morning's catches the move.
    time.time = eastern(13, 17, 1)
    plan = plans.read_plan(repo_paths(home), FRIDAY)
    assert plan is not None
    where = planner.standings(repo_paths(home), plan, DAILY, time.now())
    assert {where[pull.key].status for pull in plan.pulls if pull.collector == transactions.COLLECTOR} == {
        Status.DONE
    }
