"""What the ticks say: how cron behaved while the Mac was awake, and what happened around each wake."""

import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from scripts.probe_j1.ticks import LANES, Expected, Tick

MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Cron:
    """How cron's starts went, over every minute that had one."""

    minutes: int
    minutes_with_every_lane: int
    first: datetime
    last: datetime
    late_median: float
    late_worst: float
    start_median: float
    start_worst: float


@dataclass(frozen=True)
class Outcome:
    """What happened around one wake the probe set up."""

    expected: Expected
    finished: bool
    # One mark for each minute from when the test was armed to its end: True where the fetch lane started.
    started: list[bool]
    first_minute: datetime
    slept_at: datetime | None
    starts_while_asleep: int
    woke_at: datetime | None
    awake_minutes: int
    awake_to_the_end: bool
    lanes_at_wake: int
    # The power and the lid as the first start after the wake found them. None if it never woke.
    power: str | None
    lid: str | None
    held: bool


def _floor(when: datetime) -> datetime:
    return when.replace(second=0, microsecond=0)


def cron(ticks: list[Tick]) -> Cron | None:
    if not ticks:
        return None
    lanes_by_minute: dict[datetime, set[str]] = defaultdict(set)
    for tick in ticks:
        lanes_by_minute[tick.minute].add(tick.lane)
    late = [tick.late_seconds for tick in ticks]
    starts = [tick.start_seconds for tick in ticks]
    return Cron(
        minutes=len(lanes_by_minute),
        minutes_with_every_lane=sum(len(lanes) == len(LANES) for lanes in lanes_by_minute.values()),
        first=ticks[0].at,
        last=ticks[-1].at,
        late_median=statistics.median(late),
        late_worst=max(late),
        start_median=statistics.median(starts),
        start_worst=max(starts),
    )


def outcome(expected: Expected, ticks: list[Tick], now: datetime) -> Outcome:
    """Read one wake from the ticks. The fetch lane's ticks mark the minutes the Mac was awake."""
    fetch = {tick.minute: tick for tick in ticks if tick.lane == "fetch"}
    lanes_by_minute: dict[datetime, set[str]] = defaultdict(set)
    for tick in ticks:
        lanes_by_minute[tick.minute].add(tick.lane)

    # Cron starts a lane at the top of a minute, so the first whole minute after arming is the first
    # that must have a start, and the minute the test ends in is the last.
    first = _floor(expected.armed_at) + MINUTE
    last = _floor(min(expected.end_at, now))
    wake_minute = _floor(expected.wake_at)
    minutes = [first + index * MINUTE for index in range(max(int((last - first) / MINUTE) + 1, 0))]
    started = [minute in fetch for minute in minutes]

    if expected.kind == "stay":
        before_wake, after_wake = [], minutes
    else:
        before_wake = [minute for minute in minutes if minute < wake_minute]
        after_wake = [minute for minute in minutes if minute >= wake_minute]

    slept_at = next((minute for minute in before_wake if minute not in fetch), None)
    if expected.kind == "stay":
        slept_at = next((minute for minute in minutes if minute not in fetch), None)
    while_asleep = sum(minute in fetch for minute in before_wake if slept_at and minute > slept_at)

    woke_at = next((minute for minute in after_wake if minute in fetch), None)
    awake = 0
    if woke_at is not None:
        for minute in after_wake[after_wake.index(woke_at) :]:
            if minute not in fetch:
                break
            awake += 1
    seen = fetch.get(woke_at) if woke_at else None
    return Outcome(
        expected=expected,
        finished=now >= expected.end_at,
        started=started,
        first_minute=first,
        slept_at=slept_at,
        starts_while_asleep=while_asleep,
        woke_at=woke_at,
        awake_minutes=awake,
        awake_to_the_end=woke_at is not None and woke_at + awake * MINUTE > last,
        lanes_at_wake=len(lanes_by_minute.get(woke_at + MINUTE, set())) if woke_at else 0,
        power=seen.power if seen else None,
        lid=seen.lid if seen else None,
        held=any(tick.held_minutes for tick in fetch.values() if first <= tick.minute <= last),
    )
