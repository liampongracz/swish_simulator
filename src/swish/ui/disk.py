"""What the system's own small files say of its health: the lanes' heartbeats, the open alerts, the
morning's summary, the drift alarm, the credits left and the day's waits for the database.

Every page shows the health light and the asleep banner, so neither may cost a visit to the database.
These files are also the ones that are right when the database can't be opened. Nothing here writes, and
Streamlit isn't used here.
"""

import json
from dataclasses import dataclass, fields
from datetime import date, datetime, timedelta
from typing import Any, Literal

from swish.common import (
    EASTERN,
    LANE_SILENT_AFTER,
    LANES,
    Heartbeat,
    Lane,
    Paths,
    is_paused,
    read_heartbeat,
)
from swish.db import RECORD_WAIT_SECONDS, SLOW_VISIT_SECONDS, visit_log
from swish.db.visit_log import VisitNote

Color = Literal["green", "amber", "red"]

# How soon a problem is said: on the phone, in the morning message, or in the log alone.
_LEVELS = {"now": 0, "morning": 1, "log": 2}
# The morning's summary is looked for this many days back.
_LOOK_BACK_DAYS = 7


@dataclass(frozen=True)
class LaneStanding:
    """One lane: when cron last started it, and whether it is paused."""

    lane: Lane
    heartbeat: Heartbeat | None
    paused: bool

    def silent(self, now: datetime) -> bool:
        """Whether cron has stopped starting it, or never has."""
        return self.heartbeat is None or now - self.heartbeat.at > LANE_SILENT_AFTER


@dataclass(frozen=True)
class Alert:
    """An open problem, from the file the watch job keeps."""

    level: str
    message: str
    opened_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True)
class Summary:
    """The newest health summary, by the file the morning chain wrote it to."""

    day: date
    # The items that aren't ok, with what they say.
    warned: tuple[str, ...]
    failed: tuple[str, ...]


@dataclass(frozen=True)
class Credits:
    """The Odds API's last word on the credits."""

    remaining: int
    used: int
    at: datetime


@dataclass(frozen=True)
class Light:
    """The health light, with the reasons it isn't green."""

    color: Color
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class DiskHealth:
    """What the files said when they were read."""

    read_at: datetime
    lanes: tuple[LaneStanding, ...]
    # None where the alerts file is there and can't be read.
    alerts: tuple[Alert, ...] | None
    summary: Summary | None
    credits: Credits | None
    # The day's long waits for the database and slow visits to it.
    visits: tuple[VisitNote, ...]
    # What the hold file says, while a deploy is moving the live copy.
    hold: str | None

    @property
    def last_start(self) -> datetime | None:
        """When cron last started any lane."""
        return max((one.heartbeat.at for one in self.lanes if one.heartbeat is not None), default=None)

    @property
    def asleep(self) -> bool:
        """Whether no lane has started for 5 minutes, so that what the pages show is the last state
        stored. The laptop was asleep, or cron isn't starting swish."""
        last = self.last_start
        return last is None or self.read_at - last > LANE_SILENT_AFTER

    @property
    def light(self) -> Light:
        """Red when an alert has gone to the phone, an item of the summary failed or a lane has
        stopped. Amber when something waits for the morning message or an item warns. Else green. A
        problem that is only logged counts for nothing here."""
        red: list[str] = []
        amber: list[str] = []
        if self.asleep:
            red.append("No lane is being started.")
        else:
            silent = [one.lane for one in self.lanes if one.silent(self.read_at)]
            red += [f"The {lane} lane isn't being started." for lane in silent]
        if self.alerts is None:
            amber.append("The alerts file can't be read.")
        else:
            red += [one.message for one in self.alerts if one.level == "now"]
            amber += [one.message for one in self.alerts if one.level == "morning"]
        if self.summary is not None:
            red += self.summary.failed
            amber += self.summary.warned
            if self.summary.day < self.read_at.astimezone(EASTERN).date() - timedelta(days=1):
                amber.append(f"The newest health summary is of {self.summary.day}.")
        return Light("red" if red else "amber" if amber else "green", (*red, *amber))

    @property
    def waits(self) -> tuple[VisitNote, ...]:
        """The visits that waited a second or more for their turn, the longest wait first."""
        found = [note for note in self.visits if note.waited_seconds >= RECORD_WAIT_SECONDS]
        return tuple(sorted(found, key=lambda note: -note.waited_seconds))

    @property
    def slow_visits(self) -> tuple[VisitNote, ...]:
        """The visits that held the database for long, the longest first."""
        found = [note for note in self.visits if note.held_seconds > SLOW_VISIT_SECONDS]
        return tuple(sorted(found, key=lambda note: -note.held_seconds))


@dataclass(frozen=True)
class DriftCheck:
    """One figure of the last 30 days, as ``swish.backtest.drift`` left it."""

    check: str
    stat: str | None
    status: str
    says: str
    # What it is of, and how many of those it is read on.
    n: int
    needed: int
    value: float | None
    low: float | None
    high: float | None


@dataclass(frozen=True)
class DriftAlarm:
    """The drift alarm as the morning's scoring left it, over the days from ``first`` to ``last``."""

    day: date
    first: date
    last: date
    status: str
    checks: tuple[DriftCheck, ...]


def read_drift(paths: Paths) -> DriftAlarm | None:
    """The drift alarm's file. None where the scoring hasn't written it, or it can't be read, which the
    health summary says."""
    try:
        record = json.loads(paths.drift_file.read_text(encoding="utf-8"))
        names = [one.name for one in fields(DriftCheck)]
        return DriftAlarm(
            day=date.fromisoformat(record["day"]),
            first=date.fromisoformat(record["from"]),
            last=date.fromisoformat(record["to"]),
            status=str(record["status"]),
            checks=tuple(DriftCheck(**{name: one[name] for name in names}) for one in record["checks"]),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _alerts(paths: Paths) -> tuple[Alert, ...] | None:
    """The open problems in the order the database's copy is listed in: those that went to the phone, then
    those for the morning, and the oldest first."""
    try:
        record = json.loads(paths.alerts_file.read_text(encoding="utf-8"))
        found = [
            Alert(
                level=str(one["level"]),
                message=str(one["message"]),
                opened_at=datetime.fromisoformat(one["opened_at"]),
                sent_at=datetime.fromisoformat(one["sent_at"]) if one.get("sent_at") else None,
            )
            for one in record["alerts"]
            if one.get("closed_at") is None
        ]
        return tuple(sorted(found, key=lambda one: (_LEVELS.get(one.level, len(_LEVELS)), one.opened_at)))
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _said(items: list[dict[str, Any]], status: str) -> tuple[str, ...]:
    return tuple(
        str(one.get("message") or f"The health item {one['item']} is {status}.")
        for one in items
        if one["status"] == status
    )


def _summary(paths: Paths, today: date) -> Summary | None:
    """The newest summary there is, which before the morning chain has run is yesterday's."""
    for back in range(_LOOK_BACK_DAYS + 1):
        day = today - timedelta(days=back)
        try:
            items = json.loads(paths.health_file(day).read_text(encoding="utf-8"))["items"]
            return Summary(day, _said(items, "warn"), _said(items, "fail"))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def _credits(paths: Paths) -> Credits | None:
    try:
        record = json.loads(paths.odds_credits_file.read_text(encoding="utf-8"))
        return Credits(int(record["remaining"]), int(record["used"]), datetime.fromisoformat(record["at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _hold(paths: Paths) -> str | None:
    try:
        return paths.live_hold_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def read_disk_health(paths: Paths, now: datetime, day: date | None = None) -> DiskHealth:
    """Read the files as they stand. ``day`` is the Eastern day whose waits for the database are
    listed, today's when it isn't given."""
    today = now.astimezone(EASTERN).date()
    return DiskHealth(
        read_at=now,
        lanes=tuple(
            LaneStanding(lane, read_heartbeat(paths, lane), is_paused(paths, lane)) for lane in LANES
        ),
        alerts=_alerts(paths),
        summary=_summary(paths, today),
        credits=_credits(paths),
        visits=tuple(visit_log.read(paths, day or today)),
        hold=_hold(paths),
    )
