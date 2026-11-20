"""The record of long waits for the database and slow visits to it.

A visit should be one small piece of work, and nobody should wait long for their turn. The door writes
a line here each time either rule is bent, by the limits in ``connection.py``. The daily health summary
can then say how long the longest wait was and which program kept the others waiting.
"""

import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime

from swish.common import EASTERN, Paths


@dataclass(frozen=True)
class VisitNote:
    """One visit that waited long for its turn, or took long once it had it."""

    at: datetime
    pid: int
    command: str
    waited_seconds: float
    held_seconds: float
    # The program that had the database when this one began to wait, as it described itself.
    waited_for: str | None


def this_program() -> str:
    """This program as a person would know it: its command line."""
    return " ".join(["swish", *sys.argv[1:]]) if sys.argv else "swish"


def record(paths: Paths, waited: float, held: float, waited_for: str | None) -> None:
    """Write one visit down. It never raises: the record must not break the visit it describes."""
    now = datetime.now(UTC)
    note = {
        "at": now.isoformat(),
        "pid": os.getpid(),
        "command": this_program(),
        "waited_seconds": round(waited, 3),
        "held_seconds": round(held, 3),
        "waited_for": waited_for,
    }
    try:
        file = paths.writable(paths.database_visits_file(now.astimezone(EASTERN).date()))
        file.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(handle, (json.dumps(note) + "\n").encode("utf-8"))
        finally:
            os.close(handle)
    except OSError:
        return


def read(paths: Paths, day: date) -> list[VisitNote]:
    """The visits written down on one Eastern day, in the order they ended."""
    try:
        text = paths.database_visits_file(day).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    notes: list[VisitNote] = []
    for line in text.splitlines():
        try:
            raw = json.loads(line)
            notes.append(
                VisitNote(
                    at=datetime.fromisoformat(raw["at"]),
                    pid=int(raw["pid"]),
                    command=str(raw["command"]),
                    waited_seconds=float(raw["waited_seconds"]),
                    held_seconds=float(raw["held_seconds"]),
                    waited_for=raw.get("waited_for"),
                )
            )
        except (ValueError, KeyError, TypeError):
            continue  # Half a line, left by a program that lost power.
    return notes
