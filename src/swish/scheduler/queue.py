"""The run queue: ops.run_requests, and every change a request goes through.

The design is in the Scheduler tab, under "When projections are run" and "When a job's time has
passed". What was chosen is in docs/decisions/2026-12-19-the-run-queue.md.

A run is one game at one cutoff, and every run starts as a row here. ``request_runs`` adds the rows
in the react lane, and ``projection_runs`` takes them in the run lane. This module is the only one
that writes the table, so the rules a request lives by are in one place:

- **A scored request** (morning, afternoon or pre-tip) is made once for a game and a day, however
  many times the game is looked at.
- **A news request** replaces the one already waiting for its game, so five changes in a minute
  make one run. Its cutoff is the moment the run lane takes it, so the run sees everything read by
  then.
- **The run lane takes** a what-if request first, then the scored ones by when each should start,
  then the news ones with the earliest tip first.
- **A scored request not taken within 15 minutes of its cutoff is missed.** It is left out of live
  scoring, and a news request is made in its place, so that what is shown is current.
- **A game that is postponed, or has tipped, loses its waiting requests.**
- **A request left running by a run lane that was stopped** is taken up again once. Left running a
  second time, it has failed.

Each function here is given a connection from ``swish.db.visit`` and writes in one transaction. The
queue as it last stood is also kept in a file, which the watch job and ``swish status`` read, since
neither opens the database.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import duckdb

from swish.common import EASTERN, Paths, runs
from swish.db import transaction
from swish.scheduler import queries

# The three scored runs of a game day, and the two other kinds of request.
SCORED = runs.RUNS
NEWS, WHAT_IF = "news", "what_if"

WAITING, RUNNING, DONE, SKIPPED, REPLACED, MISSED, FAILED = (
    "waiting", "running", "done", "skipped", "replaced", "missed", "failed",
)  # fmt: skip

# What causes a news request. LATE follows a scored run that was missed.
INJURY_REPORT, LINEUPS, REFEREES, SCHEDULE = "injury_report", "lineups", "referees", "schedule"
FEATURES, MODEL_VERSION, LATE = "features", "model_version", "late"

SCHEDULER = "scheduler"

# What a request taken up again after its run lane stopped is told. One that is found running with
# this message has stopped its lane twice.
TAKEN_UP_AGAIN = "Taken up again: the run lane stopped while it ran."


@dataclass(frozen=True)
class Request:
    """One row of ops.run_requests."""

    request_id: int
    game_id: str
    kind: str
    reason: str | None
    cutoff_at: datetime
    due_at: datetime
    requested_at: datetime
    requested_by: str
    override_ids: tuple[int, ...]
    base_run_id: str | None
    status: str
    run_id: str | None
    finished_at: datetime | None
    message: str | None

    @property
    def scored(self) -> bool:
        return self.kind in SCORED

    @property
    def words(self) -> str:
        """The request as a message names it."""
        kind = self.kind.replace("_", "-")
        why = f", for {self.reason.replace('_', ' ')}" if self.reason else ""
        return f"the {kind} run of game {self.game_id}{why}"


def _request(row: Sequence[Any]) -> Request:
    values = list(row[:14])
    values[8] = tuple(values[8] or ())
    return Request(*values)


def _requests(db: duckdb.DuckDBPyConnection, statement: str, parameters: Sequence[Any] = ()) -> list[Request]:
    return [_request(row) for row in db.execute(statement, list(parameters)).fetchall()]


def read(db: duckdb.DuckDBPyConnection, request_id: int) -> Request | None:
    """One request as it stands, or None where there is none."""
    found = _requests(db, queries.REQUEST, [request_id])
    return found[0] if found else None


def _add(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    kind: str,
    reason: str | None,
    cutoff_at: datetime,
    due_at: datetime,
    now: datetime,
    requested_by: str,
) -> Request:
    """Write a new waiting request. The caller holds the transaction."""
    (request_id,) = db.execute(queries.NEXT_REQUEST_ID).fetchone() or (1,)
    new = Request(
        int(request_id), game_id, kind, reason, cutoff_at, due_at, now, requested_by, (), None, WAITING,
        None, None, None,
    )  # fmt: skip
    db.execute(
        queries.INSERT_REQUEST,
        [
            new.request_id, new.game_id, new.kind, new.reason, new.cutoff_at, new.due_at, new.requested_at,
            new.requested_by, None, None, new.status, None, None, None,
        ],
    )  # fmt: skip
    return new


def _eastern_day(moment: datetime) -> tuple[datetime, datetime]:
    """The Eastern day a moment falls on, as its first moment and the next day's."""
    start = moment.astimezone(EASTERN).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def enqueue_scored(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    kind: str,
    cutoff_at: datetime,
    due_at: datetime,
    now: datetime,
) -> Request | None:
    """Ask for one of a game's three scored runs. Returns None where the game already has that run's
    request for the day of the cutoff, whatever became of it, so asking every minute makes one.

    A news request of the game waiting since before the cutoff is closed as replaced: the scored
    run reads everything that news run would have. One asked for after the cutoff keeps its place."""
    if kind not in SCORED:
        raise ValueError(f"{kind} isn't a scored run. They are {', '.join(SCORED)}.")
    with transaction(db):
        if db.execute(queries.SCORED_REQUEST, [game_id, kind, *_eastern_day(cutoff_at)]).fetchone():
            return None
        took = f"The {kind.replace('_', '-')} run took its place."
        db.execute(queries.REPLACE_NEWS_BEFORE, [now, took, game_id, cutoff_at])
        return _add(db, game_id, kind, None, cutoff_at, due_at, now, SCHEDULER)


def enqueue_news(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    reason: str,
    now: datetime,
    requested_by: str = SCHEDULER,
) -> Request:
    """Ask for a game to be run again because something it depends on changed. A news request
    already waiting for the game is replaced, so a game never has two."""
    with transaction(db):
        return _news(db, game_id, reason, now, requested_by)


def _news(
    db: duckdb.DuckDBPyConnection, game_id: str, reason: str, now: datetime, requested_by: str = SCHEDULER
) -> Request:
    words = reason.replace("_", " ")
    db.execute(queries.REPLACE_WAITING_NEWS, [now, f"A newer request, for {words}, took its place.", game_id])
    return _add(db, game_id, NEWS, reason, now, now, now, requested_by)


def claim_next(db: duckdb.DuckDBPyConnection, now: datetime) -> Request | None:
    """Take the next waiting request whose time has come, and mark it running. None when nothing
    waits. A news request's cutoff becomes this moment."""
    with transaction(db):
        found = _requests(db, queries.NEXT_REQUEST, [now])
        if not found:
            return None
        taken = found[0]
        cutoff_at = now if taken.kind == NEWS else taken.cutoff_at
        db.execute(queries.TAKE_REQUEST, [cutoff_at, taken.request_id])
    after = read(db, taken.request_id)
    assert after is not None
    return after


def finish(
    db: duckdb.DuckDBPyConnection,
    request_id: int,
    status: str,
    now: datetime,
    *,
    run_id: str | None = None,
    message: str | None = None,
) -> None:
    """Give a request its final status: done, skipped, missed or failed."""
    with transaction(db):
        db.execute(queries.FINISH_REQUEST, [status, now, run_id, message, request_id])


def expire_late_scored(db: duckdb.DuckDBPyConnection, now: datetime, late_after: timedelta) -> list[Request]:
    """Mark as missed every scored request still waiting more than ``late_after`` past its cutoff,
    and ask for a news run of each of their games that can still be run. Returns the missed ones.

    A scored run made an hour late would be honest about its data, but it wasn't there to act on at
    its time, and live scores should hold only runs that were."""
    missed: list[Request] = []
    to_run: dict[str, None] = {}
    with transaction(db):
        for row in db.execute(queries.LATE_SCORED, [now, now - late_after]).fetchall():
            late, can_run = _request(row), bool(row[14])
            minutes = int((now - late.cutoff_at).total_seconds() // 60)
            message = f"Not started by {minutes} minutes after its cutoff, so it is left out of live scoring."
            db.execute(queries.FINISH_REQUEST, [MISSED, now, None, message, late.request_id])
            missed.append(late)
            if can_run:
                to_run[late.game_id] = None
        for game_id in to_run:
            _news(db, game_id, LATE, now)
    return missed


def drop_for_game(db: duckdb.DuckDBPyConnection, game_id: str, message: str, now: datetime) -> int:
    """Drop a game's waiting requests, as when it is postponed. Returns how many there were."""
    with transaction(db):
        waiting = _requests(db, queries.WAITING_OF_GAME, [game_id])
        for request in waiting:
            db.execute(queries.FINISH_REQUEST, [SKIPPED, now, None, message, request.request_id])
    return len(waiting)


def drop_for_games_gone(db: duckdb.DuckDBPyConnection, now: datetime) -> list[Request]:
    """Drop the waiting requests of every game that has tipped or is no longer to be played. A
    scored request whose game tipped first is missed. Anything else is skipped."""
    with transaction(db):
        rows = db.execute(queries.WAITING_FOR_NO_GAME, [now]).fetchall()
        for row in rows:
            request, status = _request(row), str(row[14])
            if status == "postponed":
                outcome, message = SKIPPED, "The game was postponed."
            elif request.scored:
                outcome, message = MISSED, "The game tipped before the run started."
            else:
                outcome, message = SKIPPED, "The game has tipped."
            db.execute(queries.FINISH_REQUEST, [outcome, now, None, message, request.request_id])
    return [_request(row) for row in rows]


def recover(db: duckdb.DuckDBPyConnection, now: datetime) -> list[Request]:
    """Put back every request a stopped run lane left running, to be taken again. One that was put
    back before has stopped its lane twice, and has failed. Returns the ones put back.

    Only the holder of the queue's lock may call this, since only it knows no run is under way."""
    again: list[Request] = []
    with transaction(db):
        for request in _requests(db, queries.RUNNING_REQUESTS):
            if request.message == TAKEN_UP_AGAIN:
                message = "The run lane stopped twice while it ran."
                db.execute(queries.FINISH_REQUEST, [FAILED, now, None, message, request.request_id])
            else:
                db.execute(queries.RETURN_REQUEST, [TAKEN_UP_AGAIN, request.request_id])
                again.append(request)
    return again


# The queue's file.

# A request that was missed or failed is told of for this long.
TOLD_FOR = timedelta(hours=12)


def _brief(request: Request) -> dict[str, Any]:
    return {
        "request_id": request.request_id,
        "game_id": request.game_id,
        "kind": request.kind,
        "reason": request.reason,
        "status": request.status,
        "cutoff_at": request.cutoff_at.isoformat(),
        "due_at": request.due_at.isoformat(),
        "finished_at": request.finished_at.isoformat() if request.finished_at else None,
        "message": request.message,
    }


def summary(db: duckdb.DuckDBPyConnection, now: datetime) -> dict[str, Any]:
    """The queue as it stands: the requests that wait or run, how many of today's ended each way,
    and those missed or failed in the last hours."""
    today, _ = _eastern_day(now)
    counts = db.execute(queries.REQUEST_COUNTS, [today]).fetchall()
    return {
        "written_at": now.isoformat(),
        "open": [_brief(request) for request in _requests(db, queries.OPEN_REQUESTS)],
        "today": {str(status): int(count) for status, count in counts},
        "gone_wrong": [
            _brief(request) for request in _requests(db, queries.REQUESTS_GONE_WRONG, [now - TOLD_FOR])
        ],
    }


def write_summary(paths: Paths, found: dict[str, Any]) -> None:
    """Keep the queue's summary in its file, whole or not at all. A summary that says what the file
    already says, but for when it was written, is not written again."""
    file = paths.writable(paths.run_queue_file)
    before = read_summary(paths)
    if before is not None and {**before, "written_at": None} == {**found, "written_at": None}:
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    staged = file.with_name(f"{file.name}.new")
    staged.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    staged.replace(file)


def read_summary(paths: Paths) -> dict[str, Any] | None:
    """The queue as it was last written down. None before the first request, or if the file can't
    be read."""
    try:
        found = json.loads(paths.run_queue_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None
