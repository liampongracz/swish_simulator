"""The three runs of a game day and the moment each projects a game from."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest

from swish.common.clock import EASTERN
from swish.common.errors import SwishError
from swish.common.runs import AFTERNOON, MORNING, PRE_TIP, RUNS, cutoff_of, next_run

DAY = date(2026, 1, 19)
EVENING_TIP = datetime(2026, 1, 19, 19, 30, tzinfo=EASTERN)
MATINEE_TIP = datetime(2026, 1, 19, 13, 0, tzinfo=EASTERN)


def test_the_morning_run_is_at_ten_eastern_or_an_hour_before_a_tip_earlier_than_eleven() -> None:
    assert cutoff_of(MORNING, DAY, EVENING_TIP) == datetime(2026, 1, 19, 10, tzinfo=EASTERN)
    assert cutoff_of(MORNING, DAY, MATINEE_TIP) == datetime(2026, 1, 19, 10, tzinfo=EASTERN)
    # A game in Paris or Abu Dhabi can tip at ten in the morning, Eastern. Before the review its
    # morning cutoff was the tip itself, and the feature builder refuses a game that has started.
    overseas = datetime(2026, 1, 19, 10, 0, tzinfo=EASTERN)
    assert cutoff_of(MORNING, DAY, overseas) == datetime(2026, 1, 19, 9, tzinfo=EASTERN)
    assert all(cutoff_of(run, DAY, overseas) < overseas for run in RUNS)


def test_a_game_that_tips_by_eleven_has_both_day_runs_at_one_moment() -> None:
    """The design's own rule, an hour before the tip for each. The game still has its three runs."""
    tip_at = datetime(2026, 1, 19, 10, 30, tzinfo=EASTERN)
    assert cutoff_of(MORNING, DAY, tip_at) == cutoff_of(AFTERNOON, DAY, tip_at) == tip_at - timedelta(hours=1)
    assert next_run(DAY, tip_at, tip_at - timedelta(hours=2)) == (MORNING, tip_at - timedelta(hours=1))
    assert next_run(DAY, tip_at, tip_at - timedelta(hours=1)) == (PRE_TIP, tip_at - timedelta(minutes=15))


def test_the_afternoon_run_is_at_five_or_an_hour_before_an_early_tip() -> None:
    assert cutoff_of(AFTERNOON, DAY, EVENING_TIP) == datetime(2026, 1, 19, 17, tzinfo=EASTERN)
    assert cutoff_of(AFTERNOON, DAY, MATINEE_TIP) == MATINEE_TIP - timedelta(hours=1)


def test_the_pre_tip_run_is_fifteen_minutes_before_the_tip() -> None:
    assert cutoff_of(PRE_TIP, DAY, EVENING_TIP) == datetime(2026, 1, 19, 19, 15, tzinfo=EASTERN)


def test_the_next_run_is_the_first_whose_moment_has_not_come() -> None:
    def coming(tip: datetime, hour: int, minute: int = 0) -> tuple[str, datetime] | None:
        return next_run(DAY, tip, datetime(2026, 1, 19, hour, minute, tzinfo=EASTERN))

    assert coming(EVENING_TIP, 9) == (MORNING, datetime(2026, 1, 19, 10, tzinfo=EASTERN))
    # At the moment itself the run is due, and the one to wait for is the next.
    assert coming(EVENING_TIP, 10) == (AFTERNOON, datetime(2026, 1, 19, 17, tzinfo=EASTERN))
    assert coming(MATINEE_TIP, 11) == (AFTERNOON, datetime(2026, 1, 19, 12, tzinfo=EASTERN))
    assert coming(MATINEE_TIP, 12) == (PRE_TIP, datetime(2026, 1, 19, 12, 45, tzinfo=EASTERN))
    assert coming(MATINEE_TIP, 12, 45) is None and coming(EVENING_TIP, 23) is None


def test_every_run_has_a_cutoff_and_a_run_there_isnt_is_refused() -> None:
    assert all(cutoff_of(run, DAY, EVENING_TIP) < EVENING_TIP for run in RUNS)
    with pytest.raises(SwishError, match=re.escape("There is no midnight run")):
        cutoff_of("midnight", DAY, EVENING_TIP)


@pytest.mark.parametrize(
    "tip_at",
    [
        datetime(2026, 3, 8, 3, 10, tzinfo=EASTERN),  # Ten minutes after the clocks went forward.
        datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=EASTERN),  # The second 1:30 AM of the night.
    ],
)
def test_a_change_of_the_clocks_just_before_the_tip_does_not_move_a_run(tip_at: datetime) -> None:
    day = tip_at.date()
    in_utc = tip_at.astimezone(UTC)

    for run, minutes in ((MORNING, 60), (AFTERNOON, 60), (PRE_TIP, 15)):
        cutoff = cutoff_of(run, day, tip_at)
        assert in_utc - cutoff.astimezone(UTC) == timedelta(minutes=minutes), run
        assert cutoff_of(run, day, in_utc).astimezone(UTC) == cutoff.astimezone(UTC), run


def test_the_next_run_is_told_right_in_the_hour_the_clocks_repeat() -> None:
    day = date(2026, 11, 1)

    def at(minute: int, fold: int) -> datetime:
        return datetime(2026, 11, 1, 1, minute, fold=fold, tzinfo=EASTERN)

    # The tip is at the first 1:30 AM, so its last run is at the first 1:15. The second 1:10 is 55 minutes
    # later, though the clock on the wall reads less.
    assert next_run(day, at(30, fold=0), at(10, fold=0)) == (PRE_TIP, at(15, fold=0))
    assert next_run(day, at(30, fold=0), at(10, fold=1)) is None
    # And the first 1:20 is before the second 1:15.
    assert next_run(day, at(30, fold=1), at(20, fold=0)) is not None
    for now in (at(10, fold=1), at(20, fold=0)):
        in_utc = now.astimezone(UTC)
        assert next_run(day, at(30, fold=1), now) == next_run(day, at(30, fold=1), in_utc)


def test_a_now_without_a_time_zone_is_refused() -> None:
    with pytest.raises(SwishError, match="has no time zone, so the next run can't be told"):
        next_run(DAY, EVENING_TIP, datetime(2026, 1, 19, 9))


@pytest.mark.parametrize("run", RUNS)
def test_a_tip_without_a_time_zone_is_refused(run: str) -> None:
    with pytest.raises(SwishError, match="has no time zone"):
        cutoff_of(run, DAY, datetime(2026, 1, 19, 19, 30))
