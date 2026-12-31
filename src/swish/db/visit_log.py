"""The record of long waits for the database and slow visits to it.

A visit should be one small piece of work, and nobody should wait long for their turn. The door writes
a line here each time either rule is bent, by the limits in ``connection.py``. The daily health summary
can then say how long the longest wait was and which program kept the others waiting.

A line says who made the visit three times over, since "swish lane run" is many jobs and one job is many
visits: the program's command line, the lane's job it was working on (``working_on``), and the function
that opened the database. It also says how much of the time went on opening the file and on closing
it, which is when DuckDB writes what the visit changed into the file.
"""

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import FrameType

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
    # The lane's job the program was working on. None for a program that isn't a lane.
    job: str | None = None
    # The function that opened the database, such as swish.parsers.load_odds._write.
    where: str | None = None
    # How much of ``held_seconds`` went on opening the file, and on closing it.
    opening_seconds: float = 0.0
    closing_seconds: float = 0.0

    @property
    def who(self) -> str:
        """Who made the visit, as closely as the line says."""
        parts = [self.command]
        if self.job is not None:
            parts.append(f"job {self.job}")
        if self.where is not None:
            parts.append(f"in {self.where}")
        return ", ".join(parts)


# The lane's job this program is working on.
_job: ContextVar[str | None] = ContextVar("swish_visit_job", default=None)
# The modules a visit goes through on its way in and out, which aren't who asked for it.
_DOOR = ("contextlib", "swish.db.connection", "swish.db.copies", "swish.db.door", __name__)


@contextmanager
def working_on(job: str) -> Iterator[None]:
    """Used by a lane around one job: a visit made meanwhile is written down as that job's."""
    token = _job.set(job)
    try:
        yield
    finally:
        _job.reset(token)


def this_program() -> str:
    """This program as a person would know it: its command line."""
    return " ".join(["swish", *sys.argv[1:]]) if sys.argv else "swish"


def this_visitor() -> str:
    """This program with the job it is working on, for the note its visit leaves in the lock file."""
    job = _job.get()
    return this_program() if job is None else f"{this_program()}, job {job}"


def _asked_from() -> str | None:
    """The function whose ``with visit(...)`` this is, found by walking up from here."""
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if module not in _DOOR:
            return f"{module}.{frame.f_code.co_qualname}"
        frame = frame.f_back
    return None


def record(
    paths: Paths,
    waited: float,
    held: float,
    waited_for: str | None,
    *,
    opening: float = 0.0,
    closing: float = 0.0,
) -> None:
    """Write one visit down. It never raises: the record must not break the visit it describes."""
    now = datetime.now(UTC)
    note = {
        "at": now.isoformat(),
        "pid": os.getpid(),
        "command": this_program(),
        "waited_seconds": round(waited, 3),
        "held_seconds": round(held, 3),
        "waited_for": waited_for,
        "job": _job.get(),
        "where": _asked_from(),
        "opening_seconds": round(opening, 3),
        "closing_seconds": round(closing, 3),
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
                    job=raw.get("job"),
                    where=raw.get("where"),
                    opening_seconds=float(raw.get("opening_seconds", 0.0)),
                    closing_seconds=float(raw.get("closing_seconds", 0.0)),
                )
            )
        except (ValueError, KeyError, TypeError):
            continue  # Half a line, left by a program that lost power.
    return notes
