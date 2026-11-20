"""The probe's ticks: one line for each start of a lane by cron, and the wakes the probe expects."""

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

LANES = ("fetch", "react", "run", "bulk")

# A lane that last started longer ago than this has slept through at least one minute.
JUST_WOKE_AFTER = timedelta(seconds=90)


@dataclass(frozen=True)
class Tick:
    """One start of a lane. Only the fetch lane's ticks say what the power and the lid were."""

    at: datetime
    lane: str
    late_seconds: float
    start_seconds: float
    power: str | None = None
    lid: str | None = None
    held_minutes: int | None = None

    @property
    def minute(self) -> datetime:
        return self.at.replace(second=0, microsecond=0)


@dataclass(frozen=True)
class Expected:
    """A wake the probe set up: a sleep test, or one morning of the repeating wake."""

    name: str
    armed_at: datetime
    wake_at: datetime
    end_at: datetime
    hold_minutes: int = 0
    # "wake": the Mac is put to sleep and a wake is scheduled. "stay": it is held awake from the start
    # and the lid is closed on it, with no wake scheduled.
    kind: str = "wake"
    # What was arranged when the test was armed: the lid as the person said they would leave it, and
    # the power as pmset gave it. None for a morning of the repeating wake.
    lid: str | None = None
    power: str | None = None


def _file(folder: Path, lane: str) -> Path:
    return folder / "ticks" / f"{lane}.jsonl"


def record(folder: Path, tick: Tick) -> None:
    file = _file(folder, tick.lane)
    file.parent.mkdir(parents=True, exist_ok=True)
    line = {**asdict(tick), "at": tick.at.isoformat()}
    with file.open("a") as handle:
        handle.write(json.dumps(line) + "\n")


def read(folder: Path, lane: str | None = None) -> list[Tick]:
    """Every tick kept, oldest first. A line cut short by a sleep is left out."""
    ticks: list[Tick] = []
    for name in (lane,) if lane else LANES:
        file = _file(folder, name)
        if not file.is_file():
            continue
        for line in file.read_text().splitlines():
            try:
                fields: dict[str, Any] = json.loads(line)
                ticks.append(Tick(**{**fields, "at": datetime.fromisoformat(fields["at"])}))
            except (ValueError, TypeError, KeyError):
                continue
    return sorted(ticks, key=lambda tick: tick.at)


def last_at(folder: Path, lane: str) -> datetime | None:
    """When a lane last started, from the end of its file."""
    file = _file(folder, lane)
    if not file.is_file():
        return None
    with file.open("rb") as handle:
        handle.seek(max(file.stat().st_size - 2000, 0))
        lines = handle.read().decode(errors="replace").splitlines()
    for line in reversed(lines):
        try:
            return datetime.fromisoformat(json.loads(line)["at"])
        except (ValueError, TypeError, KeyError):
            continue
    return None


# The wakes the probe expects.


def save_test(folder: Path, expected: Expected) -> None:
    tests = folder / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    fields = {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in asdict(expected).items()
    }
    (tests / f"{expected.name}.json").write_text(json.dumps(fields, indent=1))


def save_repeat(folder: Path, clock_time: str | None, hold_minutes: int, now: datetime) -> None:
    """Keep the repeating wake the probe set, or forget it when ``clock_time`` is None."""
    file = folder / "repeat.json"
    if clock_time is None:
        file.unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"at": clock_time, "hold_minutes": hold_minutes, "set_at": now.isoformat()}))


def expected_wakes(folder: Path, now: datetime, watch_minutes: int = 20) -> list[Expected]:
    """Every wake the probe set up that has begun by ``now``: each sleep test and each morning so far."""
    found: list[Expected] = []
    for file in sorted((folder / "tests").glob("*.json")):
        fields = json.loads(file.read_text())
        for key in ("armed_at", "wake_at", "end_at"):
            fields[key] = datetime.fromisoformat(fields[key])
        found.append(Expected(**fields))
    repeat = folder / "repeat.json"
    if repeat.is_file():
        fields = json.loads(repeat.read_text())
        hour, minute = (int(part) for part in fields["at"].split(":"))
        set_at = datetime.fromisoformat(fields["set_at"])
        day = set_at.astimezone().date()
        while True:
            # The repeating wake is in the Mac's own time zone, as pmset takes it.
            local = datetime(day.year, day.month, day.day, hour, minute).astimezone()
            wake_at = local.astimezone(UTC)
            day += timedelta(days=1)
            if wake_at > now:
                break
            if wake_at > set_at:
                hold = int(fields["hold_minutes"])
                found.append(
                    Expected(
                        name=f"morning-{local:%Y-%m-%d}",
                        armed_at=max(set_at, wake_at - timedelta(hours=10)),
                        wake_at=wake_at,
                        end_at=wake_at + timedelta(minutes=max(hold, watch_minutes)),
                        hold_minutes=hold,
                    )
                )
    return sorted(found, key=lambda expected: expected.wake_at)


def hold_due(folder: Path, now: datetime) -> int:
    """How many minutes to hold the Mac awake, if it has just woken for a wake that asks for a hold."""
    for expected in expected_wakes(folder, now + timedelta(minutes=1)):
        if expected.kind != "wake":
            continue
        if expected.hold_minutes and abs(now - expected.wake_at) <= timedelta(minutes=3):
            return expected.hold_minutes
    return 0
