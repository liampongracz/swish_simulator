"""The three scored runs of a game day, and the moment each projects a game from.

The scheduler starts them, the backtest walks past dates at the same moments, and a model fitted on
past games reads those games as they stood at these moments.
"""

from datetime import UTC, date, datetime, time, timedelta

from swish.common.clock import EASTERN
from swish.common.errors import SwishError

MORNING, AFTERNOON, PRE_TIP = "morning", "afternoon", "pre_tip"
RUNS = (MORNING, AFTERNOON, PRE_TIP)
MORNING_AT = time(10)
AFTERNOON_AT = time(17)
# The morning and the afternoon run are this long before the tip of a game that starts early.
MORNING_BEFORE_TIP = timedelta(minutes=60)
AFTERNOON_BEFORE_TIP = timedelta(minutes=60)
PRE_TIP_BEFORE_TIP = timedelta(minutes=15)


def _in_utc(at: datetime) -> datetime:
    return at.astimezone(UTC)


def _before(tip_at: datetime, by: timedelta) -> datetime:
    """The moment this long before a tip, in the tip's own time zone.

    It is worked out in UTC. Python subtracts from a time in one zone by the clock on the wall, which is
    an hour out when the clocks change in between.
    """
    return (tip_at.astimezone(UTC) - by).astimezone(tip_at.tzinfo)


def cutoff_of(run: str, game_date: date, tip_at: datetime) -> datetime:
    """The moment a run projects a game from.

    The morning run is at 10:00 AM Eastern on the game's day, and the afternoon run at 5:00 PM.
    Each is 60 minutes before the tip if that is earlier: a game played overseas can tip before
    10:00 AM Eastern. The pre-tip run is 15 minutes before the tip.

    A game that tips by 11:00 AM therefore has its morning and its afternoon run at one moment. Both are
    made all the same, so that every game has its three scored runs, and what is kept by a cutoff is kept
    by the run as well.

    Raises SwishError for a run there isn't, and for a tip without a time zone, which could be any of
    several moments.
    """
    if tip_at.tzinfo is None:
        raise SwishError(f"The tip at {tip_at} has no time zone, so no run's moment can be told from it.")
    if run == MORNING:
        by_the_clock = datetime.combine(game_date, MORNING_AT, tzinfo=EASTERN)
        return min(by_the_clock, _before(tip_at, MORNING_BEFORE_TIP), key=_in_utc)
    if run == AFTERNOON:
        by_the_clock = datetime.combine(game_date, AFTERNOON_AT, tzinfo=EASTERN)
        return min(by_the_clock, _before(tip_at, AFTERNOON_BEFORE_TIP), key=_in_utc)
    if run == PRE_TIP:
        return _before(tip_at, PRE_TIP_BEFORE_TIP)
    raise SwishError(f"There is no {run} run. The runs are {', '.join(RUNS)}.")


def next_run(game_date: date, tip_at: datetime, now: datetime) -> tuple[str, datetime] | None:
    """The next of a game's scored runs whose moment hasn't come, with that moment. None once the
    pre-tip run's has.

    Raises SwishError for a tip or a ``now`` without a time zone.
    """
    if now.tzinfo is None:
        raise SwishError(f"The time {now} has no time zone, so the next run can't be told from it.")
    coming = [(run, cutoff_of(run, game_date, tip_at)) for run in RUNS]
    return next(((run, cutoff) for run, cutoff in coming if _in_utc(cutoff) > _in_utc(now)), None)
