"""The run queue: ops.run_requests, and every change a request goes through.

The design is in the Scheduler tab, under "When projections are run" and "When a job's time has
passed". What was chosen is in docs/decisions/2026-12-19-the-run-queue.md.

A run is one game at one cutoff, and every run starts as a row here. ``request_runs`` adds the rows
in the react lane, and ``projection_runs`` takes them in the run lane. An override, and a run asked
for by hand in the UI, add a news request too, through ``swish.db.run_queue``, which holds what adding
a row needs. Everything that happens to a request after that is in this module, so the rules a request
lives by are in one place:

- **A scored request** (morning, afternoon or pre-tip) is made once for a game and a day, however
  many times the game is looked at.
- **A news request** replaces the one already waiting for its game, so five changes in a minute
  make one run. Its cutoff is the moment the run lane takes it, so the run sees everything read by
  then.
- **The run lane takes** a what-if request first, then the scored ones by when each should start,
  then the news ones with the earliest tip first, so today's games go before tomorrow's.
- **A scored request not taken within 15 minutes of its cutoff is missed.** It is left out of live
  scoring, and a news request is made in its place, so that what is shown is current.
- **A game that is postponed, or has tipped, loses its waiting requests.**
- **A request left running by a run lane that was stopped** is taken up again once. Left running a
  second time, it has failed. One whose run was made and priced before the stop is done, and isn't run
  again. A scored request stays open for its shadow run after its own is priced, so that is where a stop
  is most likely to fall.

Each function here is given a connection from ``swish.db.visit`` and writes in one transaction. The
queue as it last stood is also kept in a file, which the watch job and ``swish status`` read, since
neither opens the database. The react lane and the run lane both write that file, each inside the visit
it read the queue in. Only one of them can have the database at a time, so an older look at the queue
never takes the place of a newer one.
"""

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, TypedDict

import duckdb
from pydantic import AfterValidator, TypeAdapter

from swish.common import EASTERN, Paths, runs, write_whole
from swish.db import run_queue, transaction
from swish.db.run_queue import (
    DONE,
    FAILED,
    FEATURES,
    INJURY_REPORT,
    LATE,
    LINEUPS,
    MANUAL,
    MISSED,
    MODEL_VERSION,
    NEWS,
    OVERRIDE,
    REFEREES,
    REPLACED,
    RUNNING,
    SCHEDULE,
    SCHEDULER,
    SCORED,
    SKIPPED,
    UI,
    WAITING,
    WHAT_IF,
    Request,
    enqueue_news,
    request_of,
)
from swish.scheduler import queries

__all__ = [
    "DONE",
    "FAILED",
    "FEATURES",
    "INJURY_REPORT",
    "LATE",
    "LINEUPS",
    "MANUAL",
    "MISSED",
    "MODEL_VERSION",
    "NEWS",
    "NO_SHADOW",
    "OVERRIDE",
    "REFEREES",
    "REPLACED",
    "RUNNING",
    "SCHEDULE",
    "SCHEDULER",
    "SCORED",
    "SKIPPED",
    "TAKEN_UP_AGAIN",
    "TOLD_FOR",
    "UI",
    "WAITING",
    "WHAT_IF",
    "Recovered",
    "Request",
    "claim_next",
    "drop_for_game",
    "drop_for_games_gone",
    "eastern_day",
    "enqueue_news",
    "enqueue_scored",
    "expire_late_scored",
    "finish",
    "note_run",
    "others_at_cutoff",
    "read",
    "read_summary",
    "recover",
    "scored_to_come",
    "summary",
    "write_summary",
]

# How long before a cutoff its runs count as near, and how long after the last moment they are asked for.
_GRACE = timedelta(minutes=1)

# What a request taken up again after its run lane stopped is told. One that is found running with
# this message has stopped its lane twice.
TAKEN_UP_AGAIN = "Taken up again: the run lane stopped while it ran."

# What a scored request says where its shadow run couldn't be made. The run itself stands.
NO_SHADOW = "The run without its overrides couldn't be made"


def _requests(db: duckdb.DuckDBPyConnection, statement: str, parameters: Sequence[Any] = ()) -> list[Request]:
    return [request_of(row) for row in db.execute(statement, list(parameters)).fetchall()]


def read(db: duckdb.DuckDBPyConnection, request_id: int) -> Request | None:
    """One request as it stands, or None where there is none."""
    found = _requests(db, queries.REQUEST, [request_id])
    return found[0] if found else None


def eastern_day(moment: datetime) -> tuple[datetime, datetime]:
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
        if db.execute(queries.SCORED_REQUEST, [game_id, kind, *eastern_day(cutoff_at)]).fetchone():
            return None
        took = f"The {kind.replace('_', '-')} run took its place."
        db.execute(queries.REPLACE_NEWS_BEFORE, [now, took, game_id, cutoff_at])
        return run_queue.add(db, game_id, kind, None, cutoff_at, due_at, now, SCHEDULER)


def scored_to_come(db: duckdb.DuckDBPyConnection, now: datetime, start_within: timedelta) -> bool:
    """Whether a scored run is about to be asked for: its cutoff is a minute away or less, or has
    passed, and its request isn't in the queue yet. The react lane asks for it once the cutoff's files
    are read, ``start_within`` after the cutoff at the latest, and a minute's grace is given on top."""
    games = db.execute(queries.GAMES_IN_VIEW, [now, now + timedelta(days=1)]).fetchall()
    near = {
        (str(game_id), kind, cutoff.astimezone(EASTERN).date())
        for game_id, game_date, tip_at in games
        for kind in SCORED
        if now - start_within - _GRACE <= (cutoff := runs.cutoff_of(kind, game_date, tip_at)) <= now + _GRACE
    }
    if not near:
        return False
    asked = db.execute(queries.SCORED_REQUESTS_SINCE, [now - start_within - _GRACE]).fetchall()
    return bool(near - {(str(game), str(kind), at.astimezone(EASTERN).date()) for game, kind, at in asked})


def claim_next(
    db: duckdb.DuckDBPyConnection,
    now: datetime,
    *,
    besides: Collection[str] = (),
    news_before: datetime | None = None,
) -> Request | None:
    """Take the next waiting request whose time has come, and mark it running. None when nothing
    waits. A news request's cutoff becomes this moment.

    A request of a game in ``besides`` is left waiting, and so is a news request of a game that tips
    at ``news_before`` or later, where that is given. A what-if request waits for neither: somebody is
    looking at the page, and it is compared with a run that was made before."""
    with transaction(db):
        found = _requests(db, queries.NEXT_REQUEST, [now, sorted(besides), news_before])
        if not found:
            return None
        taken = found[0]
        cutoff_at = now if taken.kind == NEWS else taken.cutoff_at
        db.execute(queries.TAKE_REQUEST, [cutoff_at, taken.request_id])
    after = read(db, taken.request_id)
    assert after is not None
    return after


def others_at_cutoff(db: duckdb.DuckDBPyConnection, request: Request) -> list[str]:
    """The games whose own scored request at the same cutoff still waits, in the order they will be
    taken. None for a news run, whose cutoff is its own."""
    if not request.scored:
        return []
    waiting = _requests(db, queries.WAITING_AT_CUTOFF, [request.cutoff_at, request.request_id])
    return [one.game_id for one in waiting]


def note_run(db: duckdb.DuckDBPyConnection, request_id: int, run_id: str) -> None:
    """Give a request that is still running the run it has so far: the one its first look is in, or a
    scored run whose shadow run is still to be made."""
    with transaction(db):
        db.execute(queries.NOTE_RUN, [run_id, request_id])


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
            late, can_run = request_of(row), bool(row[14])
            minutes = int((now - late.cutoff_at).total_seconds() // 60)
            message = f"Not started by {minutes} minutes after its cutoff, so it is left out of live scoring."
            db.execute(queries.FINISH_REQUEST, [MISSED, now, None, message, late.request_id])
            missed.append(late)
            if can_run:
                to_run[late.game_id] = None
        for game_id in to_run:
            run_queue.add_news(db, game_id, LATE, now)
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
            request, status = request_of(row), str(row[14])
            if status == "postponed":
                outcome, message = SKIPPED, "The game was postponed."
            elif request.scored:
                outcome, message = MISSED, "The game tipped before the run started."
            else:
                outcome, message = SKIPPED, "The game has tipped."
            db.execute(queries.FINISH_REQUEST, [outcome, now, None, message, request.request_id])
    return [request_of(row) for row in rows]


@dataclass(frozen=True)
class Recovered:
    """The requests a stopped run lane left running: those put back in the queue, and those closed, as
    they stand now."""

    again: tuple[Request, ...] = ()
    closed: tuple[Request, ...] = ()


def recover(db: duckdb.DuckDBPyConnection, now: datetime) -> Recovered:
    """Put back every request a stopped run lane left running, to be taken again, unless there is no
    more to do for it:

    - One whose run was made and priced is done. It isn't run a second time, nor called missed. If its
      shadow run was still owed, it says that there is none.
    - One that was put back before has stopped its lane twice, and has failed.
    - A news request whose game has a newer one waiting gives way to that, so a game never has two.

    Only the holder of the queue's lock may call this, since only it knows no run is under way."""
    again: list[Request] = []
    closed: list[int] = []
    with transaction(db):
        for request in _requests(db, queries.RUNNING_REQUESTS):
            made = db.execute(queries.RUN_MADE, [request.request_id]).fetchone()
            waiting = _requests(db, queries.WAITING_OF_GAME, [request.game_id])
            newer = next((one for one in waiting if one.kind == NEWS), None)
            run_id: str | None = None
            message: str | None = None
            if made is not None:
                outcome, run_id = DONE, str(made[0])
                if request.scored and made[1]:
                    message = f"{NO_SHADOW}: the run lane stopped first."
            elif request.message == TAKEN_UP_AGAIN:
                outcome, message = FAILED, "The run lane stopped twice while it ran."
            elif request.kind == NEWS and newer is not None:
                outcome, message = REPLACED, run_queue.overtaken_by(newer.reason or NEWS)
            else:
                db.execute(queries.RETURN_REQUEST, [TAKEN_UP_AGAIN, request.request_id])
                again.append(request)
                continue
            db.execute(queries.FINISH_REQUEST, [outcome, now, run_id, message, request.request_id])
            closed.append(request.request_id)
    ended = (read(db, request_id) for request_id in closed)
    return Recovered(tuple(again), tuple(one for one in ended if one is not None))


# The queue's file.

# A request that was missed or failed is told of for this long: a day, so that one from just after a
# morning message is still told of in the next, and an hour more for the day the clocks go back.
TOLD_FOR = timedelta(hours=25)


def _a_time(text: str) -> str:
    datetime.fromisoformat(text)
    return text


_Time = Annotated[str, AfterValidator(_a_time)]


class _Brief(TypedDict):
    """A request as the summary has it."""

    request_id: int
    game_id: str
    kind: str
    reason: str | None
    status: str
    cutoff_at: _Time
    due_at: _Time
    finished_at: _Time | None
    message: str | None


class _Summary(TypedDict):
    """The summary, which is read by the status command, the watch job and the run lane."""

    written_at: _Time
    open: list[_Brief]
    today: dict[str, int]
    gone_wrong: list[_Brief]


_SUMMARY = TypeAdapter(_Summary)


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
    today, _ = eastern_day(now)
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
    already says, but for when it was written, is not written again.

    The caller is still in the visit it made the summary in, so that the file moves only forwards."""
    file = paths.writable(paths.run_queue_file)
    before = read_summary(paths)
    if before is not None and {**before, "written_at": None} == {**found, "written_at": None}:
        return
    write_whole(file, json.dumps(found, indent=1) + "\n")


def read_summary(paths: Paths) -> dict[str, Any] | None:
    """The queue as it was last written down. None before the first request, or if the file can't be read
    or lacks a part of what a reader counts on."""
    try:
        found: dict[str, Any] = json.loads(paths.run_queue_file.read_text(encoding="utf-8"))
        _SUMMARY.validate_python(found)
    except (OSError, ValueError):
        return None
    return found
