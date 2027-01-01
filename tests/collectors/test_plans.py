"""Plan files: a day's list of pulls with pull IDs that never change, and the record of each try."""

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from swish.collectors import CollectorError, plans
from swish.collectors.plans import Attempt, PlannedPull
from swish.common import Environment, WrongEnvironmentError, write_whole
from tests.collectors.helpers import at_once, plan_some_days
from tests.helpers import make_paths, repo_paths

DAY = date(2026, 11, 13)
NOW = datetime(2026, 11, 13, 11, 5, tzinfo=UTC)


def pull(
    endpoint: str = "boxscoretraditionalv3", game: str = "0022600140", reason: str = "scheduled"
) -> PlannedPull:
    return PlannedPull(
        collector="games",
        source="nba_stats",
        endpoint=endpoint,
        params={"GameID": game},
        season="2026-27",
        game_date=date(2026, 11, 12),
        game_id=game,
        label=f"BOS-at-PHI_{game}",
        reason=reason,
        due_at=NOW,
    )


def test_a_plan_is_written_with_a_pull_id_for_each_pull(home: Path) -> None:
    paths = repo_paths(home)
    assert plans.read_plan(paths, DAY) is None and plans.days(paths) == []

    plan = plans.write_plan(paths, DAY, [pull(), pull("gamerotation")], settled=True, now=NOW)

    assert [each.pull_id for each in plan.pulls] == [1, 2]
    assert (plan.day, plan.written_at, plan.settled, plan.complete) == (DAY, NOW, True, False)
    assert paths.plan_file(DAY) == paths.plans / "2026-11-13.json"
    assert plans.read_plan(paths, DAY) == plan
    assert plans.days(paths) == [DAY]
    # A pull is filed in the archive with its ID, so a file can be traced to the pull that asked for it.
    filed = plan.pulls[0].archive_pull()
    assert (filed.pull_id, filed.game_id, filed.params) == (1, "0022600140", {"GameID": "0022600140"})


def test_planning_a_day_again_keeps_its_pulls_and_their_ids_and_adds_the_new_ones(home: Path) -> None:
    paths = repo_paths(home)
    first = plans.write_plan(paths, DAY, [pull(), pull("gamerotation")], settled=False, now=NOW)
    later = NOW + timedelta(hours=1)

    # The same pulls again change nothing, not even the time the plan was written.
    assert plans.write_plan(paths, DAY, [pull("gamerotation"), pull()], settled=False, now=later) == first

    # A game that has finished since adds its pulls. A pull that is no longer asked for stays.
    second = plans.write_plan(paths, DAY, [pull(), pull(game="0022600141")], settled=True, now=later)
    assert [(each.pull_id, each.endpoint, each.game_id) for each in second.pulls] == [
        (1, "boxscoretraditionalv3", "0022600140"),
        (2, "gamerotation", "0022600140"),
        (3, "boxscoretraditionalv3", "0022600141"),
    ]
    assert (second.written_at, second.settled) == (later, True)
    # A second pull of the same file is a pull of its own.
    third = plans.write_plan(paths, DAY, [pull(reason="repull")], settled=False, now=later)
    assert third.pulls[-1].pull_id == 4 and third.settled


def test_pull_ids_run_on_across_days_and_survive_a_lost_counter(home: Path) -> None:
    paths = repo_paths(home)
    plans.write_plan(paths, DAY, [pull(), pull("gamerotation")], settled=True, now=NOW)
    paths.plans_pull_id_file.unlink()
    next_day = plans.write_plan(paths, DAY + timedelta(days=1), [pull("playbyplayv3")], settled=True, now=NOW)
    assert [each.pull_id for each in next_day.pulls] == [3]
    assert paths.plans_pull_id_file.read_text() == "4\n"


def test_a_lost_counter_carries_on_past_a_damaged_plan(home: Path) -> None:
    paths = repo_paths(home)
    plans.write_plan(paths, DAY, [pull(), pull("gamerotation")], settled=True, now=NOW)
    later = DAY + timedelta(days=1)
    plans.write_plan(paths, later, [pull("playbyplayv3")], settled=True, now=NOW)
    plans.record_attempt(paths, later, Attempt(pull_id=7, at=NOW, result="failed"))
    # The counter was cut to nothing by a power cut, and so was most of a past day's plan.
    paths.plans_pull_id_file.write_text("")
    damaged = paths.plan_file(DAY).read_text()
    paths.plan_file(DAY).write_text(damaged[: damaged.index("gamerotation")])

    next_day = plans.write_plan(paths, later + timedelta(days=1), [pull()], settled=True, now=NOW)
    # Above every ID that can still be read, the attempts' too, and above any the damaged plan lost.
    assert [each.pull_id for each in next_day.pulls] == [10_008]


def test_a_counter_that_fell_behind_never_gives_the_days_own_pulls_ids_again(home: Path) -> None:
    paths = repo_paths(home)
    plans.write_plan(paths, DAY, [pull(), pull("gamerotation")], settled=True, now=NOW)
    paths.plans_pull_id_file.write_text("1\n")
    plan = plans.write_plan(paths, DAY, [pull("playbyplayv3")], settled=True, now=NOW)
    assert [each.pull_id for each in plan.pulls] == [1, 2, 3]


def test_the_counter_is_on_the_drive_before_the_plan_that_uses_its_ids(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    written: list[tuple[str, bool]] = []

    def note(file: Path, text: str, *, flushed: bool = False) -> None:
        written.append((file.name, flushed))
        write_whole(file, text, flushed=flushed)

    monkeypatch.setattr(plans, "write_whole", note)
    plans.write_plan(paths, DAY, [pull()], settled=True, now=NOW)
    assert written == [("_next_pull_id", True), ("2026-11-13.json", True)]


def test_two_programs_that_plan_at_once_never_hand_out_the_same_id(home: Path) -> None:
    at_once(plan_some_days, home, 2)
    paths = repo_paths(home)
    found = [plans.read_plan(paths, day) for day in plans.days(paths)]
    ids = [each.pull_id for plan in found if plan is not None for each in plan.pulls]
    assert len(found) == 10 and sorted(ids) == list(range(1, 21))


def test_a_day_marked_complete_opens_again_when_it_gets_another_pull(home: Path) -> None:
    paths = repo_paths(home)
    plans.mark_complete(paths, plans.write_plan(paths, DAY, [pull()], settled=True, now=NOW))
    marked = plans.read_plan(paths, DAY)
    assert marked is not None and marked.complete
    assert plans.write_plan(paths, DAY, [pull()], settled=True, now=NOW).complete
    assert not plans.write_plan(paths, DAY, [pull("gamerotation")], settled=True, now=NOW).complete


def test_a_day_that_got_a_pull_since_it_was_looked_at_is_not_marked_complete(home: Path) -> None:
    paths = repo_paths(home)
    looked_at = plans.write_plan(paths, DAY, [pull()], settled=True, now=NOW)
    # Another program adds a pull while this one is still fetching.
    newer = plans.write_plan(paths, DAY, [pull("gamerotation")], settled=True, now=NOW)
    plans.mark_complete(paths, looked_at)
    found = plans.read_plan(paths, DAY)
    assert found is not None and not found.complete
    plans.mark_complete(paths, newer)
    found = plans.read_plan(paths, DAY)
    assert found is not None and found.complete


def test_each_try_is_one_line_and_a_line_cut_short_is_passed_over(home: Path) -> None:
    paths = repo_paths(home)
    assert plans.read_attempts(paths, DAY) == {}
    failed = Attempt(pull_id=2, at=NOW, result="failed", detail="stats.nba.com answered 403", tries=4)
    saved = Attempt(
        pull_id=2, at=NOW + timedelta(hours=1), result="saved", path="nba_stats/x.json.gz", file_id=9
    )
    other = Attempt(pull_id=5, at=NOW, result="unchanged", path="nba_live/y.json.gz", file_id=3)
    for attempt in (failed, other, saved):
        plans.record_attempt(paths, DAY, attempt)
    with paths.attempts_file(DAY).open("a") as file:
        file.write('{"pull_id": 7, "at": "2026-11-13T1')

    assert paths.attempts_file(DAY).read_text().count("\n") == 3
    assert plans.read_attempts(paths, DAY) == {2: [failed, saved], 5: [other]}
    assert plans.read_attempts(paths, DAY + timedelta(days=1)) == {}


def test_a_plan_that_cannot_be_read_or_written_says_so(home: Path) -> None:
    paths = repo_paths(home)
    paths.plan_file(DAY).write_text("{not a plan")
    with pytest.raises(CollectorError, match=r"2026-11-13\.json can't be read"):
        plans.read_plan(paths, DAY)

    missing = make_paths(home / "empty", Environment.DEV)
    with pytest.raises(CollectorError, match="Run `swish doctor`"):
        plans.write_plan(missing, DAY, [pull()], settled=True, now=NOW)


def test_dev_cannot_write_plans_into_live(home: Path) -> None:
    dev = repo_paths(home, Environment.DEV)
    live = repo_paths(home, Environment.LIVE)
    dev.plans.rmdir()
    dev.plans.symlink_to(live.plans)
    with pytest.raises(WrongEnvironmentError):
        plans.write_plan(dev, DAY, [pull()], settled=True, now=NOW)
    with pytest.raises(WrongEnvironmentError):
        plans.record_attempt(dev, DAY, Attempt(pull_id=1, at=NOW, result="saved"))
    assert list(live.plans.iterdir()) == []


def test_a_try_is_read_though_it_was_added_straight_after_half_a_line(home: Path) -> None:
    paths = repo_paths(home)
    at = datetime(2026, 11, 13, 14, tzinfo=UTC)
    first, second, third = (
        Attempt(pull_id=number, at=at, result="saved", detail=detail, path="a/b.json")
        for number, detail in ((1, ""), (2, 'the "x" part of {it} is gone at Josés'), (3, ""))
    )
    plans.record_attempt(paths, DAY, first)
    file = paths.attempts_file(DAY)
    whole = second.model_dump_json()
    # The power went inside the é, which is two bytes, and the program after that added its next try
    # right behind it.
    torn = whole.encode()[: whole.encode().index("é".encode()) + 1]
    with file.open("ab") as handle:
        handle.write(torn + second.model_dump_json().encode() + b"\n" + torn)
    # A try is now added on a line of its own.
    plans.record_attempt(paths, DAY, third)
    assert plans.read_attempts(paths, DAY) == {1: [first], 2: [second], 3: [third]}
    assert file.read_bytes().count(torn) == 3


def test_a_try_is_on_the_drive_before_it_counts_as_written_down(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    sizes: list[int] = []
    flush = os.fsync

    def note(handle: int) -> None:
        sizes.append(os.fstat(handle).st_size)
        flush(handle)

    monkeypatch.setattr(os, "fsync", note)
    plans.record_attempt(
        paths, DAY, Attempt(pull_id=1, at=datetime(2026, 11, 13, tzinfo=UTC), result="failed")
    )
    assert sizes[0] == paths.attempts_file(DAY).stat().st_size > 0
