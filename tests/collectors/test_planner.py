"""The planner: what a day's plan holds, where each pull stands, and which day a run starts from."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from swish.archive import Archive, Saved
from swish.collectors import planner, plans
from swish.collectors.planner import Status
from swish.collectors.plans import Attempt, PlannedPull
from swish.collectors.sources import schedule
from swish.common import EASTERN, Paths
from tests.archive.helpers import json_reply
from tests.collectors.helpers import DAILY, TIMED, eastern, schedule_file
from tests.helpers import FakeClock, repo_paths

FRIDAY = date(2026, 11, 13)
START = eastern(13, 6)


def the_schedule(fetched_at: datetime = START) -> schedule.Schedule:
    return replace(schedule.read(schedule_file()), fetched_at=fetched_at)


# The collecting day.


def test_a_collecting_day_starts_at_six_in_the_morning_eastern() -> None:
    assert planner.day_start(FRIDAY, DAILY) == datetime(2026, 11, 13, 11, 0, tzinfo=UTC)
    assert planner.collecting_day(eastern(13, 6, 0), DAILY) == FRIDAY
    assert planner.collecting_day(eastern(13, 5, 59), DAILY) == date(2026, 11, 12)
    assert planner.collecting_day(eastern(13, 23, 30), DAILY) == FRIDAY
    # A game that ends after midnight belongs to the night before, and so does a run at 1 AM.
    assert planner.collecting_day(eastern(14, 1, 0), DAILY) == FRIDAY
    # In summer the same Eastern time is an hour earlier in UTC.
    assert planner.day_start(date(2026, 6, 10), DAILY) == datetime(2026, 6, 10, 10, 0, tzinfo=UTC)


# What a day's plan holds.


def test_a_day_holds_the_schedule_last_nights_games_and_second_pulls_from_two_days_back() -> None:
    pulls, settled = planner.wanted(FRIDAY, [the_schedule()], DAILY)

    assert settled
    first = pulls[0]
    assert (first.collector, first.source, first.endpoint) == ("schedule", "nba_live", "scheduleleaguev2")
    assert (first.due_at, first.expires_at, first.slot_at) == (START, START + timedelta(days=1), START)

    # Thursday the 12th had 4 games and Wednesday the 11th had 10, each with eight files.
    last_night = [pull for pull in pulls if pull.reason == "scheduled" and pull.game_id]
    second = [pull for pull in pulls if pull.reason == "repull"]
    assert len(pulls) == 1 + len(last_night) + len(second)
    assert (len(last_night), len(second)) == (4 * 8, 10 * 8)
    assert {pull.game_date for pull in last_night} == {date(2026, 11, 12)}
    assert {pull.game_date for pull in second} == {date(2026, 11, 11)}
    assert all(pull.due_at == START and pull.expires_at is None for pull in last_night + second)
    # Only a copy fetched from the day's start counts as a second pull.
    assert all(pull.not_before is None for pull in last_night)
    assert all(pull.not_before == START for pull in second)

    one = last_night[3]
    assert (one.collector, one.source, one.endpoint, one.season) == (
        "games",
        "nba_stats",
        "boxscoretraditionalv3",
        "2026-27",
    )
    assert one.game_id is not None and one.label is not None
    assert one.params["GameID"] == one.game_id and one.label.endswith(one.game_id)
    assert len({pull.key for pull in pulls}) == len(pulls)


def test_a_plan_is_not_settled_while_a_game_is_being_played_or_the_schedule_is_old() -> None:
    # Tuesday the 17th had a game still being played when the schedule was fetched.
    wednesday = date(2026, 11, 18)
    pulls, settled = planner.wanted(wednesday, [the_schedule(eastern(18, 6, 1))], DAILY)
    assert not settled
    assert len([pull for pull in pulls if pull.game_date == date(2026, 11, 17)]) == 3 * 8

    # A schedule fetched before the day began may not have last night's results.
    assert not planner.wanted(FRIDAY, [the_schedule(eastern(13, 5, 59))], DAILY)[1]
    assert planner.wanted(FRIDAY, [the_schedule(eastern(13, 6, 0))], DAILY)[1]
    # With no schedule at all, the day still has its schedule pull.
    pulls, settled = planner.wanted(FRIDAY, [], DAILY)
    assert len(pulls) == 1 and not settled


def test_planning_writes_the_plan_file_and_a_dry_plan_writes_nothing(home: Path) -> None:
    paths = repo_paths(home)
    draft = planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START, write=False)
    assert len(draft.pulls) == 113 and {pull.pull_id for pull in draft.pulls} == {0}
    assert plans.days(paths) == []

    plan = planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START)
    assert [pull.pull_id for pull in plan.pulls] == list(range(1, 114))
    assert plan.settled and plans.read_plan(paths, FRIDAY) == plan
    # A dry plan of a day that has one shows its pulls with their IDs.
    assert planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START, write=False) == plan


# Where a pull stands.


def a_game_pull(paths: Paths, reason: str = "scheduled") -> PlannedPull:
    plan = planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START)
    return next(pull for pull in plan.pulls if pull.reason == reason and pull.endpoint == "boxscorehustlev2")


def save(paths: Paths, pull: PlannedPull, at: datetime, rejected: str | None = None) -> Saved:
    result = Archive(paths, FakeClock(at)).save(pull.archive_pull(), json_reply(), rejected=rejected)
    assert isinstance(result, Saved)
    return result


def tried(
    pull: PlannedPull, at: datetime, result: str, saved: Saved | None = None, detail: str = ""
) -> Attempt:
    path = saved.companion.path if saved is not None else None
    return Attempt(pull_id=pull.pull_id, at=at, result=result, detail=detail, path=path)


def test_a_pull_is_pending_until_it_is_tried_and_done_once_its_file_is_saved(home: Path) -> None:
    paths = repo_paths(home)
    pull = a_game_pull(paths)
    later = START + timedelta(minutes=5)

    standing = planner.judge(paths, pull, [], DAILY, later)
    assert (standing.status, standing.attempts, standing.next_try_at) == (Status.PENDING, 0, START)
    assert standing.due(later) and not standing.due(START - timedelta(seconds=1))

    saved = save(paths, pull, later)
    standing = planner.judge(paths, pull, [tried(pull, later, "saved", saved)], DAILY, later)
    assert (standing.status, standing.attempts, standing.finished_at) == (Status.DONE, 1, later)
    assert standing.status.final and not standing.due(later)


def test_a_pull_whose_file_is_deleted_is_due_again(home: Path) -> None:
    paths = repo_paths(home)
    pull = a_game_pull(paths)
    saved = save(paths, pull, START)
    attempts = [tried(pull, START, "saved", saved)]
    saved.file.unlink()

    standing = planner.judge(paths, pull, attempts, DAILY, START + timedelta(hours=1))
    assert (standing.status, standing.attempts) == (Status.PENDING, 1)
    assert standing.due(START + timedelta(hours=1))


def test_a_file_fetched_outside_the_plan_counts_for_a_first_pull(home: Path) -> None:
    paths = repo_paths(home)
    pull = a_game_pull(paths)
    # Fetched by hand the evening before, with no line in the attempts file.
    by_hand = save(paths, replace_id(pull), START - timedelta(hours=9))
    standing = planner.judge(paths, pull, [], DAILY, START)
    assert (standing.status, standing.finished_at) == (Status.DONE, by_hand.companion.fetched_at)


def replace_id(pull: PlannedPull) -> PlannedPull:
    return pull.model_copy(update={"pull_id": 0})


def test_a_second_pull_needs_a_copy_fetched_once_it_was_due(home: Path) -> None:
    paths = repo_paths(home)
    second = a_game_pull(paths, "repull")
    save(paths, replace_id(second), START - timedelta(days=1))
    assert planner.judge(paths, second, [], DAILY, START).status is Status.PENDING

    # A copy fetched later, by this pull or by any other, is as corrected as a second pull would be.
    save(paths, replace_id(second), START + timedelta(hours=1))
    assert planner.judge(paths, second, [], DAILY, START + timedelta(hours=2)).status is Status.DONE


def test_a_page_found_unchanged_is_finished_with(home: Path) -> None:
    paths = repo_paths(home)
    plan = planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START)
    pull = plan.pulls[0]
    yesterday = save(paths, replace_id(pull), START - timedelta(hours=3))
    standing = planner.judge(paths, pull, [tried(pull, START, "unchanged", yesterday)], DAILY, START)
    assert (standing.status, standing.finished_at) == (Status.UNCHANGED, START)


def test_a_request_that_failed_is_tried_again_by_the_next_run(home: Path) -> None:
    paths = repo_paths(home)
    pull = a_game_pull(paths)
    attempt = tried(pull, START, "failed", detail="stats.nba.com answered 403").model_copy(
        update={"tries": 4}
    )
    standing = planner.judge(paths, pull, [attempt], DAILY, START + timedelta(minutes=1))
    assert (standing.status, standing.attempts, standing.last_error) == (
        Status.FAILED,
        4,
        "stats.nba.com answered 403",
    )
    assert standing.due(START + timedelta(minutes=1))


def test_a_file_that_still_fails_its_check_a_day_later_is_marked_unavailable(
    home: Path,
) -> None:
    paths = repo_paths(home)
    pull = a_game_pull(paths)
    reason = "the away team has no players listed"
    first = tried(pull, START, "rejected", save(paths, pull, START, rejected=reason), reason)

    standing = planner.judge(paths, pull, [first], DAILY, START + timedelta(minutes=59))
    assert (standing.status, standing.last_error) == (Status.FAILED, reason)
    assert standing.next_try_at == START + timedelta(hours=1)
    assert not standing.due(START + timedelta(minutes=59)) and standing.due(START + timedelta(hours=1))

    at_noon = START + timedelta(hours=6)
    again = tried(pull, at_noon, "rejected", save(paths, pull, at_noon, rejected=reason), reason)
    standing = planner.judge(paths, pull, [first, again], DAILY, at_noon + timedelta(minutes=1))
    assert standing.next_try_at == at_noon + timedelta(hours=1)

    # A day after the first time it was turned down it is tried once more. It is not given up on unseen.
    next_day = START + timedelta(hours=24, minutes=5)
    standing = planner.judge(paths, pull, [first, again], DAILY, next_day)
    assert standing.status is Status.FAILED and standing.due(next_day)

    # Turned down again, a day on: the source has nothing for it.
    last = tried(pull, next_day, "rejected", save(paths, pull, next_day, rejected=reason), reason)
    standing = planner.judge(paths, pull, [first, again, last], DAILY, next_day + timedelta(minutes=1))
    assert (standing.status, standing.attempts, standing.last_error) == (Status.UNAVAILABLE, 3, reason)
    assert standing.finished_at == next_day and standing.status.final

    # If the file turns up after all, by hand, the pull is done.
    save(paths, replace_id(pull), START + timedelta(days=3))
    tries = [first, again, last]
    assert planner.judge(paths, pull, tries, DAILY, START + timedelta(days=4)).status is Status.DONE


def test_a_schedule_pull_is_missed_once_its_day_has_passed(home: Path) -> None:
    paths = repo_paths(home)
    plan = planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START)
    pull = plan.pulls[0]
    failed = [tried(pull, START, "failed", detail="cdn.nba.com answered 503")]
    assert planner.judge(paths, pull, failed, DAILY, START + timedelta(hours=23)).status is Status.FAILED

    standing = planner.judge(paths, pull, failed, DAILY, START + timedelta(hours=24))
    assert (standing.status, standing.last_error) == (Status.MISSED, "cdn.nba.com answered 503")
    assert standing.finished_at == START + timedelta(days=1)
    assert planner.judge(paths, pull, [], DAILY, START + timedelta(days=9)).status is Status.MISSED


# Which day a run starts from.


def complete_day(paths: Paths, day: date) -> None:
    """Plan a day and leave every one of its pulls finished with."""
    start = planner.day_start(day, DAILY)
    plan = planner.plan_day(paths, day, [the_schedule(start)], DAILY, start)
    for pull in plan.pulls:
        if pull.game_id:
            saved = save(paths, pull, start + timedelta(minutes=1))
            plans.record_attempt(paths, day, tried(pull, start + timedelta(minutes=1), "saved", saved))
    plans.mark_complete(paths, plan)


def test_the_first_run_ever_starts_today(home: Path) -> None:
    paths = repo_paths(home)
    assert planner.first_open_day(paths, FRIDAY, DAILY, START) == FRIDAY


def test_a_run_starts_from_the_first_day_that_is_missing_or_not_complete(home: Path) -> None:
    paths = repo_paths(home)
    now = eastern(15, 6, 5)
    sunday = date(2026, 11, 15)
    complete_day(paths, date(2026, 11, 12))
    assert planner.first_open_day(paths, sunday, DAILY, now) == FRIDAY

    complete_day(paths, FRIDAY)
    assert planner.first_open_day(paths, sunday, DAILY, now) == date(2026, 11, 14)
    complete_day(paths, date(2026, 11, 14))
    assert planner.first_open_day(paths, sunday, DAILY, now) == sunday

    # A file deleted from a day that was complete opens that day again.
    plan = plans.read_plan(paths, FRIDAY)
    assert plan is not None
    attempts = plans.read_attempts(paths, FRIDAY)
    (paths.archive / str(attempts[plan.pulls[5].pull_id][0].path)).unlink()
    assert planner.first_open_day(paths, sunday, DAILY, now) == FRIDAY


def test_days_older_than_the_recheck_window_are_taken_at_their_plans_word(home: Path) -> None:
    paths = repo_paths(home)
    complete_day(paths, FRIDAY)
    plan = plans.read_plan(paths, FRIDAY)
    assert plan is not None
    attempts = plans.read_attempts(paths, FRIDAY)
    (paths.archive / str(attempts[plan.pulls[5].pull_id][0].path)).unlink()
    saturday = date(2026, 11, 14)

    # Fourteen days on, the day is still checked against the archive. A day later it is not.
    for today, opens in ((date(2026, 11, 27), FRIDAY), (date(2026, 11, 28), saturday)):
        now = planner.day_start(today, DAILY)
        assert planner.first_open_day(paths, today, DAILY, now) == opens


# Where a pull made at a set minute stands.

SLOT = eastern(13, 17, 15)


def timed_pull(paths: Paths, collector: str, slot: datetime) -> PlannedPull:
    plan = planner.plan_day(paths, FRIDAY, [the_schedule()], DAILY, START, timed=TIMED)
    return next(pull for pull in plan.pulls if pull.collector == collector and pull.slot_at == slot)


def absent(pull: PlannedPull, at: datetime) -> Attempt:
    detail = "ak-static.cms.nba.com has no such file (403)"
    return tried(pull, at, "failed", detail=detail).model_copy(update={"absent": True})


def minutes(count: float) -> timedelta:
    return timedelta(minutes=count)


def test_an_injury_report_that_is_not_there_is_asked_for_at_each_set_time_and_then_given_up(
    home: Path,
) -> None:
    paths = repo_paths(home)
    report = timed_pull(paths, "injuries", SLOT)

    standing = planner.judge(paths, report, [], DAILY, SLOT)
    assert (standing.status, standing.next_try_at) == (Status.PENDING, SLOT + minutes(1))
    assert not standing.due(SLOT) and standing.due(SLOT + minutes(1))

    # Not there a minute after its time: asked for again at two minutes, then five, then ten.
    tries = [absent(report, SLOT + minutes(1))]
    standing = planner.judge(paths, report, tries, DAILY, SLOT + minutes(1))
    assert (standing.status, standing.next_try_at) == (Status.FAILED, SLOT + minutes(2))
    assert not standing.due(SLOT + minutes(1.5))
    tries.append(absent(report, SLOT + minutes(2.5)))
    assert planner.judge(paths, report, tries, DAILY, SLOT + minutes(3)).next_try_at == SLOT + minutes(5)
    tries.append(absent(report, SLOT + minutes(5)))
    assert planner.judge(paths, report, tries, DAILY, SLOT + minutes(6)).next_try_at == SLOT + minutes(10)

    # Still not there at ten minutes: no report was issued at that time.
    tries.append(absent(report, SLOT + minutes(10)))
    standing = planner.judge(paths, report, tries, DAILY, SLOT + minutes(11))
    assert (standing.status, standing.attempts) == (Status.UNAVAILABLE, 4)
    assert standing.finished_at == SLOT + minutes(10) and standing.status.final


def test_an_injury_report_first_asked_for_long_after_its_time_is_given_up_at_once_if_not_there(
    home: Path,
) -> None:
    paths = repo_paths(home)
    report = timed_pull(paths, "injuries", SLOT)
    next_morning = START + timedelta(days=1, minutes=5)
    # It never expires, so the daily run can still fetch it the next day.
    assert planner.judge(paths, report, [], DAILY, next_morning).due(next_morning)

    standing = planner.judge(paths, report, [absent(report, next_morning)], DAILY, next_morning)
    assert standing.status is Status.UNAVAILABLE


def test_an_injury_report_whose_request_failed_is_due_again_and_a_saved_one_is_done(home: Path) -> None:
    paths = repo_paths(home)
    report = timed_pull(paths, "injuries", SLOT)
    failed = [tried(report, SLOT + minutes(1), "failed", detail="ak-static.cms.nba.com gave no answer")]
    standing = planner.judge(paths, report, failed, DAILY, SLOT + minutes(2))
    assert standing.status is Status.FAILED and standing.due(SLOT + minutes(2))
    # A request that failed says nothing about whether the report exists, however late it is.
    late = [*failed, tried(report, SLOT + minutes(30), "failed", detail="no answer")]
    assert planner.judge(paths, report, late, DAILY, SLOT + minutes(31)).status is Status.FAILED

    saved = save(paths, report, SLOT + minutes(31))
    tries = [*late, tried(report, SLOT + minutes(31), "saved", saved)]
    assert planner.judge(paths, report, tries, DAILY, SLOT + minutes(32)).status is Status.DONE


def test_a_poll_that_was_never_made_is_missed_once_the_next_poll_is_due(home: Path) -> None:
    paths = repo_paths(home)
    poll = timed_pull(paths, "lineups", SLOT)
    assert poll.expires_at == SLOT + minutes(5)

    assert planner.judge(paths, poll, [], DAILY, SLOT - minutes(1)).status is Status.PENDING
    assert planner.judge(paths, poll, [], DAILY, SLOT + minutes(4)).due(SLOT + minutes(4))
    standing = planner.judge(paths, poll, [], DAILY, SLOT + minutes(5))
    assert (standing.status, standing.finished_at) == (Status.MISSED, SLOT + minutes(5))

    # A request that failed and wasn't made good in time is a miss too.
    failed = [tried(poll, SLOT, "failed", detail="stats.nba.com gave no answer")]
    assert planner.judge(paths, poll, failed, DAILY, SLOT + minutes(1)).due(SLOT + minutes(1))
    assert planner.judge(paths, poll, failed, DAILY, SLOT + minutes(5)).status is Status.MISSED


def test_a_poll_the_source_answered_without_having_the_file_is_unavailable_not_missed(
    home: Path,
) -> None:
    paths = repo_paths(home)
    poll = timed_pull(paths, "lineups", SLOT)
    tries = [absent(poll, SLOT)]

    # The next poll asks again, so this one is not asked for a second time.
    standing = planner.judge(paths, poll, tries, DAILY, SLOT + minutes(1))
    assert standing.status is Status.FAILED and not standing.due(SLOT + minutes(4))
    standing = planner.judge(paths, poll, tries, DAILY, SLOT + minutes(5))
    assert standing.status is Status.UNAVAILABLE


def test_a_poll_is_done_only_by_its_own_fetch_and_unchanged_when_the_page_is_the_same(home: Path) -> None:
    paths = repo_paths(home)
    poll = timed_pull(paths, "lineups", SLOT)
    # Another poll of the same file saved a copy in this poll's time. That is not this poll's doing.
    other = save(paths, replace_id(poll), SLOT + minutes(1))
    assert planner.judge(paths, poll, [], DAILY, SLOT + minutes(2)).status is Status.PENDING

    same = [tried(poll, SLOT + minutes(2), "unchanged", other)]
    standing = planner.judge(paths, poll, same, DAILY, SLOT + minutes(9))
    assert (standing.status, standing.finished_at) == (Status.UNCHANGED, SLOT + minutes(2))


def test_a_referee_page_not_posted_yet_is_asked_for_again_after_ten_minutes(home: Path) -> None:
    paths = repo_paths(home)
    first = eastern(13, 8, 45)
    poll = timed_pull(paths, "referees", first)
    reason = "it doesn't show November 13, 2026, so the day's assignments aren't posted"
    turned_down = [tried(poll, first, "rejected", save(paths, poll, first, rejected=reason), reason)]

    standing = planner.judge(paths, poll, turned_down, DAILY, first + minutes(1))
    assert (standing.status, standing.next_try_at) == (Status.FAILED, first + minutes(10))
    assert not standing.due(first + minutes(9)) and standing.due(first + minutes(10))

    # Once the next hourly poll is due, that one carries on asking and this one is closed.
    standing = planner.judge(paths, poll, turned_down, DAILY, first + minutes(60))
    assert (standing.status, standing.last_error) == (Status.UNAVAILABLE, reason)


def odds_pull(paths: Paths, slot: datetime) -> PlannedPull:
    wanted = PlannedPull(
        collector="odds", source="odds_api", endpoint="odds", season="2026-27", game_date=START.date(),
        slot_at=slot, reason="scheduled", due_at=slot, timed=True, expires_at=slot + minutes(5),
        retry_turned_down_seconds=8 * 86400,
    )  # fmt: skip
    return plans.write_plan(paths, START.date(), [wanted], False, START).pulls[0]


def test_an_odds_answer_that_cost_nothing_is_a_failure_and_one_that_cost_credits_is_not(home: Path) -> None:
    paths = repo_paths(home)
    slot = eastern(13, 10)
    pull = odds_pull(paths, slot)

    def where(cost: int | None, at: datetime) -> planner.Standing:
        paths.attempts_file(START.date()).unlink(missing_ok=True)
        tried = Attempt(
            pull_id=pull.pull_id, at=slot + minutes(1), result="rejected", detail="x", credits=cost
        )
        plans.record_attempt(paths, START.date(), tried)
        plan = plans.read_plan(paths, START.date())
        assert plan is not None
        return planner.standings(paths, plan, DAILY, at)[pull.key]

    for nothing in (None, 0):
        # The next run asks again, and if nothing of the snapshot is had, the next morning buys it back.
        assert where(nothing, slot + minutes(2)).due(slot + minutes(2))
        assert where(nothing, slot + minutes(6)).status is Status.MISSED
    assert not where(30, slot + minutes(2)).due(slot + minutes(2))
    assert where(30, slot + minutes(6)).status is Status.UNAVAILABLE


def test_a_collecting_day_keeps_its_start_when_the_clocks_change() -> None:
    # Clocks go back at 2 AM on 1 November 2026, and forward at 2 AM on 14 March 2027.
    for year, month, day in ((2026, 11, 1), (2027, 3, 14)):
        sunday = date(year, month, day)
        before = datetime(year, month, day, 5, 59, tzinfo=EASTERN)
        assert planner.collecting_day(before, DAILY) == sunday - timedelta(days=1)
        assert planner.collecting_day(before + minutes(1), DAILY) == sunday
        assert planner.day_start(sunday, DAILY) == before + minutes(1)
        night = datetime(year, month, day, 0, 30, tzinfo=EASTERN)
        assert planner.collecting_day(night, DAILY) == sunday - timedelta(days=1)
