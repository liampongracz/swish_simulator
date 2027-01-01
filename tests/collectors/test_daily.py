"""The daily run: schedule first, then every day from the first one that isn't complete, in order."""

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, companion_files, read_companion
from swish.collectors import CollectorError, daily, planner, plans
from swish.collectors.daily import RunReport
from swish.collectors.fetcher import Answer, Fetcher, Request, Result
from swish.collectors.planner import Status
from tests.collectors.helpers import (
    DAILY,
    SETTINGS,
    STATS_GAME,
    SavedResponses,
    blank_summary,
    changed,
    eastern,
    game_of,
    saved,
    two_games_a_day,
)
from tests.helpers import FakeClock, repo_paths

# With two games a date, a day's plan is the schedule, 16 files from last night and 16 second pulls.
A_DAY = 1 + 16 + 16
THURSDAY, FRIDAY, SATURDAY = date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 14)


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


def run(home: Path, transport: SavedResponses, time: FakeClock, **how: Any) -> RunReport:
    paths = repo_paths(home)
    fetcher = Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)
    transport.requests.clear()
    return daily.run(paths, DAILY, fetcher, time, **how)


def game_files(home: Path) -> Counter[tuple[str | None, str]]:
    """How many good files the archive holds for each game and endpoint."""
    return Counter(
        (companion.game_id, companion.endpoint)
        for file in companion_files(repo_paths(home))
        if (companion := read_companion(file)).game_id and not companion.rejected
    )


def test_the_first_run_plans_today_and_fetches_it_and_a_second_run_fetches_only_the_schedule(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    report = run(home, transport, time)

    assert (report.today, report.first_day, [work.day for work in report.days]) == (FRIDAY, FRIDAY, [FRIDAY])
    assert report.schedule is not None and report.schedule.result is Result.SAVED
    # The schedule comes first. Then last night's games and the second pulls, one request each.
    assert transport.asked()[0] == "scheduleleaguev2" and len(transport.requests) == A_DAY
    assert len(report.outcomes) == A_DAY - 1
    assert report.statuses(FRIDAY) == {Status.DONE: A_DAY}
    assert report.complete == [FRIDAY]
    plan = plans.read_plan(repo_paths(home), FRIDAY)
    assert plan is not None and plan.complete and len(plan.pulls) == A_DAY
    # Each file carries the ID of the pull that asked for it.
    files = {read_companion(file).pull_id for file in companion_files(repo_paths(home))}
    assert files == {pull.pull_id for pull in plan.pulls}

    again = run(home, transport, time)
    assert transport.asked() == ["scheduleleaguev2"]
    assert again.schedule is not None and again.schedule.result is Result.UNCHANGED
    assert again.outcomes == [] and again.complete == [FRIDAY]


def test_after_three_files_are_deleted_the_next_run_fetches_exactly_those_three(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    run(home, transport, time)
    time.advance(3600)
    paths = repo_paths(home)
    files = [
        read_companion(file)
        for file in sorted(companion_files(paths))
        if read_companion(file).endpoint in ("boxscorehustlev2", "playbyplay", "gamerotation")
    ]
    deleted = [files[0], files[5], files[-1]]
    for companion in deleted:
        (paths.archive / companion.path).unlink()

    report = run(home, transport, time)

    # The schedule, as at the start of every run, and then the three files and nothing else.
    assert transport.asked()[0] == "scheduleleaguev2" and len(transport.requests) == 4
    asked = zip(transport.requests[1:], transport.asked()[1:], strict=True)
    assert sorted((game_of(request), name) for request, name in asked) == sorted(
        (companion.game_id, companion.endpoint) for companion in deleted
    )
    assert [outcome.result for outcome in report.outcomes] == [Result.SAVED] * 3
    assert report.statuses(FRIDAY) == {Status.DONE: A_DAY} and report.complete == [FRIDAY]


def test_a_day_that_gets_a_pull_from_another_run_meanwhile_stays_open(
    home: Path, transport: SavedResponses
) -> None:
    paths, time = repo_paths(home), FakeClock(eastern(13, 6, 5))
    get = transport.get

    def while_another_plans(request: Request, timeout: float) -> Answer:
        plan = plans.read_plan(paths, FRIDAY)
        if plan is not None and plan.settled:
            transport.get = get  # type: ignore[method-assign]
            of_a_game = next(pull for pull in plan.pulls if pull.game_id)
            one_more = of_a_game.model_copy(update={"pull_id": 0, "game_id": "0022609999"})
            plans.write_plan(paths, FRIDAY, [one_more], settled=True, now=time.now())
        return get(request, timeout)

    transport.get = while_another_plans  # type: ignore[method-assign]
    report = run(home, transport, time)
    # The run saw the plan without that pull to its end, and everything in it was done.
    assert report.complete == [] and report.statuses(FRIDAY) == {Status.DONE: A_DAY, Status.PENDING: 1}
    plan = plans.read_plan(paths, FRIDAY)
    assert plan is not None and not plan.complete


def test_a_run_whose_last_complete_day_is_two_days_back_catches_up_in_order(
    home: Path, transport: SavedResponses
) -> None:
    run(home, transport, FakeClock(eastern(12, 6, 5)))

    # Nothing ran on Friday. The next run is on Saturday morning.
    report = run(home, transport, FakeClock(eastern(14, 6, 5)))

    assert (report.first_day, [work.day for work in report.days]) == (FRIDAY, [FRIDAY, SATURDAY])
    order = [outcome.job.pull.pull_id for outcome in report.outcomes]
    friday = plans.read_plan(repo_paths(home), FRIDAY)
    saturday = plans.read_plan(repo_paths(home), SATURDAY)
    assert friday is not None and saturday is not None
    friday_ids = {pull.pull_id for pull in friday.pulls}
    # Every pull of Friday's plan is fetched before any of Saturday's.
    fridays = [pull_id in friday_ids for pull_id in order]
    assert fridays == sorted(fridays, reverse=True) and any(fridays) and not all(fridays)
    assert report.complete == [FRIDAY, SATURDAY]
    # Friday's schedule can't be fetched any more, and everything else is done.
    assert report.statuses(FRIDAY) == {Status.DONE: A_DAY - 1, Status.MISSED: 1}
    assert report.statuses(SATURDAY) == {Status.DONE: A_DAY}


def test_catching_up_fetches_a_game_once_when_its_first_and_second_pulls_are_both_due(
    home: Path, transport: SavedResponses
) -> None:
    run(home, transport, FakeClock(eastern(12, 6, 5)))
    report = run(home, transport, FakeClock(eastern(14, 6, 5)))

    # Thursday's games are Friday's first pulls and Saturday's second pulls. One fetch serves both.
    thursday_games = {
        pull.game_id for work in report.days for pull in work.plan.pulls if pull.game_date == THURSDAY
    }
    assert len(thursday_games) == 2
    held = game_files(home)
    assert all(held[game, "boxscoresummaryv3"] == 1 for game in thursday_games)
    # Friday's 32 game files, and of Saturday's only Friday night's 16: its second pulls are already served.
    assert len(report.outcomes) == 32 + 16
    assert report.statuses(SATURDAY) == {Status.DONE: A_DAY}


def test_a_game_is_fetched_a_second_time_two_days_later(home: Path, transport: SavedResponses) -> None:
    for day in (12, 13, 14):
        report = run(home, transport, FakeClock(eastern(day, 6, 5)))
        assert report.first_day == report.today and len(report.outcomes) == A_DAY - 1
    plan = plans.read_plan(repo_paths(home), SATURDAY)
    assert plan is not None
    second = {pull.game_id for pull in plan.pulls if pull.reason == "repull"}
    held = game_files(home)
    assert len(second) == 2 and all(held[game, "playbyplayv3"] == 2 for game in second)


def test_a_box_score_that_is_not_out_is_tried_again_after_an_hour_and_given_up_a_day_later(
    home: Path, transport: SavedResponses
) -> None:
    def no_players(whole: Any) -> None:
        for side in ("homeTeam", "awayTeam"):
            whole["boxScoreMatchups"][side]["players"] = []

    paths = repo_paths(home)
    run(home, transport, FakeClock(eastern(12, 6, 5)))
    time = FakeClock(eastern(13, 6, 5))
    draft = run(home, transport, time, dry_run=True)
    game = next(pull.game_id for pull in draft.days[0].plan.pulls if pull.game_date == THURSDAY)
    assert game is not None
    # The NBA never built the matchup box score of one of Thursday's games.
    empty = changed(saved(f"nba_stats/boxscorematchupsv3_{STATS_GAME}"), no_players)
    transport.for_game["boxscorematchupsv3", game] = empty.replace(STATS_GAME.encode(), game.encode())

    report = run(home, transport, time)
    assert Counter(outcome.result for outcome in report.outcomes) == {
        Result.SAVED: A_DAY - 2,
        Result.REJECTED: 1,
    }
    assert report.statuses(FRIDAY) == {Status.DONE: A_DAY - 1, Status.FAILED: 1} and report.complete == []

    # Half an hour later it is too soon to ask again.
    time.advance(1800)
    assert run(home, transport, time).outcomes == [] and transport.asked() == ["scheduleleaguev2"]

    # After the hour it is asked for again, and is still empty.
    time.advance(1800)
    report = run(home, transport, time)
    assert [outcome.result for outcome in report.outcomes] == [Result.REJECTED]
    assert transport.asked() == ["scheduleleaguev2", "boxscorematchupsv3"]

    # A day after the first try it is asked for once more, and then marked unavailable. By then it is
    # Saturday, whose plan holds the game's second pull. That is a pull of its own, with its own day.
    time.advance(23 * 3600 + 600)
    report = run(home, transport, time)
    assert (report.first_day, [outcome.result for outcome in report.outcomes].count(Result.REJECTED)) == (
        FRIDAY,
        1,
    )
    friday = plans.read_plan(paths, FRIDAY)
    assert friday is not None and friday.complete and FRIDAY in report.complete
    first = next(
        pull for pull in friday.pulls if (pull.game_id, pull.endpoint) == (game, "boxscorematchupsv3")
    )
    standing = report.after[FRIDAY][first.key]
    assert standing.status is Status.UNAVAILABLE and standing.attempts == 3
    assert standing.last_error == "the away team has no players listed"

    # The next run leaves the first pull alone and asks for the second.
    time.advance(3700)
    report = run(home, transport, time)
    asked = [game_of(request) for request in transport.requests if "boxscorematchupsv3" in request.url]
    assert report.first_day == SATURDAY and asked == [game]
    assert report.statuses(SATURDAY) == {Status.DONE: A_DAY - 1, Status.FAILED: 1}

    # If the NBA builds the file after all, the second pull saves it, and the first pull is done too.
    del transport.for_game["boxscorematchupsv3", game]
    time.advance(3700)
    report = run(home, transport, time)
    assert [outcome.result for outcome in report.outcomes] == [Result.SAVED]
    assert planner.standings(paths, friday, DAILY, time.now())[first.key].status is Status.DONE
    assert report.statuses(SATURDAY) == {Status.DONE: A_DAY} and report.complete == [SATURDAY]


def test_a_summary_that_comes_back_blank_gets_the_live_box_score_on_the_next_run(
    home: Path, transport: SavedResponses
) -> None:
    paths = repo_paths(home)
    run(home, transport, FakeClock(eastern(12, 6, 5)))
    time = FakeClock(eastern(13, 6, 5))
    draft = run(home, transport, time, dry_run=True)
    game = next(pull.game_id for pull in draft.days[0].plan.pulls if pull.game_date == THURSDAY)
    assert game is not None
    # The NBA answers with a blank form for the summary box score of one of Thursday's games.
    transport.for_game["boxscoresummaryv3", game] = blank_summary(game)

    report = run(home, transport, time)
    assert Counter(outcome.result for outcome in report.outcomes) == {
        Result.SAVED: A_DAY - 2,
        Result.REJECTED: 1,
    }
    assert "boxscore" not in transport.asked() and len(report.days[0].plan.pulls) == A_DAY

    # The next run plans the live box score in its place and fetches it at once. The summary itself
    # is asked for again only after the hour.
    time.advance(600)
    report = run(home, transport, time)
    assert transport.asked() == ["scheduleleaguev2", "boxscore"]
    friday = plans.read_plan(paths, FRIDAY)
    assert friday is not None and len(friday.pulls) == A_DAY + 1
    stand_in = friday.pulls[-1]
    assert (stand_in.source, stand_in.endpoint, stand_in.game_id) == ("nba_live", "boxscore", game)
    assert (stand_in.collector, stand_in.reason, stand_in.game_date) == ("games", "scheduled", THURSDAY)
    assert report.after[FRIDAY][stand_in.key].status is Status.DONE
    assert game_files(home)[game, "boxscore"] == 1
    assert report.statuses(FRIDAY) == {Status.DONE: A_DAY, Status.FAILED: 1}

    # It is fetched once, and the plan holds one pull for it however often the day is planned again.
    time.advance(3600)
    report = run(home, transport, time)
    assert transport.asked() == ["scheduleleaguev2", "boxscoresummaryv3"]
    friday = plans.read_plan(paths, FRIDAY)
    assert friday is not None and len(friday.pulls) == A_DAY + 1

    # A day after the first try the summary is given up on. The day is complete, with the facts the
    # summary would have held in the live box score. Saturday's second pull asks for the summary once
    # more, and its plan holds a stand-in that the saved live box score already answers.
    time.advance(23 * 3600)
    report = run(home, transport, time)
    assert FRIDAY in report.complete
    summary = next(
        pull for pull in friday.pulls if (pull.game_id, pull.endpoint) == (game, "boxscoresummaryv3")
    )
    assert report.after[FRIDAY][summary.key].status is Status.UNAVAILABLE
    assert "boxscore" not in transport.asked()
    saturday = plans.read_plan(paths, SATURDAY)
    assert saturday is not None
    again = [pull for pull in saturday.pulls if pull.endpoint == "boxscore"]
    assert len(again) == 1 and report.after[SATURDAY][again[0].key].status is Status.DONE
    assert game_files(home)[game, "boxscore"] == 1


def test_pulls_left_untried_by_a_stopped_host_are_fetched_by_the_next_run(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    report = run(home, transport, time)

    counts = Counter(outcome.result for outcome in report.outcomes)
    assert counts == {Result.SAVED: 4, Result.FAILED: 1, Result.STOPPED: 27}
    # Only what was really asked for is recorded as a try.
    attempts = plans.read_attempts(repo_paths(home), FRIDAY)
    assert sum(len(tries) for tries in attempts.values()) == 1 + 4 + 1
    assert report.statuses(FRIDAY) == {Status.DONE: 5, Status.FAILED: 1, Status.PENDING: 27}
    assert report.complete == []

    time.advance(3700)
    report = run(home, transport, time)
    assert len(report.outcomes) == 28 and report.statuses(FRIDAY) == {Status.DONE: A_DAY}
    assert report.complete == [FRIDAY]


def test_without_a_fresh_schedule_the_day_stays_open(home: Path, transport: SavedResponses) -> None:
    run(home, transport, FakeClock(eastern(12, 6, 5)))
    time = FakeClock(eastern(13, 6, 5))
    transport.instead["scheduleleaguev2"] = [Answer(503, b"")] * 3
    report = run(home, transport, time)

    # The run carries on with Thursday's schedule, and stats.nba.com is still asked.
    assert report.schedule is not None and report.schedule.result is Result.FAILED
    assert Counter(outcome.result for outcome in report.outcomes)[Result.SAVED] == 28
    friday = plans.read_plan(repo_paths(home), FRIDAY)
    assert friday is not None and not friday.settled and not friday.complete
    assert report.complete == []

    time.advance(3700)
    report = run(home, transport, time)
    assert report.first_day == FRIDAY and report.complete == [FRIDAY]
    assert report.statuses(FRIDAY) == {Status.DONE: A_DAY}


def test_a_dry_run_fetches_nothing_and_writes_nothing(home: Path, transport: SavedResponses) -> None:
    paths = repo_paths(home)
    with pytest.raises(CollectorError, match="No schedule is saved yet"):
        run(home, transport, FakeClock(eastern(12, 6, 5)), dry_run=True)
    run(home, transport, FakeClock(eastern(12, 6, 5)))
    before = sorted(file.name for file in paths.plans.iterdir())

    report = run(home, transport, FakeClock(eastern(14, 6, 5)), dry_run=True)

    assert transport.requests == [] and report.schedule is None and report.outcomes == []
    assert (report.first_day, [len(work.to_fetch) for work in report.days]) == (
        FRIDAY,
        [A_DAY - 1, A_DAY - 16],
    )
    assert sorted(file.name for file in paths.plans.iterdir()) == before


def test_a_run_can_be_told_which_day_to_start_from(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(14, 6, 5))
    report = run(home, transport, time, start=THURSDAY)
    assert [work.day for work in report.days] == [THURSDAY, FRIDAY, SATURDAY]
    assert report.complete == [THURSDAY, FRIDAY, SATURDAY]
    with pytest.raises(CollectorError, match="2026-11-15 hasn't started yet"):
        run(home, transport, time, start=date(2026, 11, 15))
