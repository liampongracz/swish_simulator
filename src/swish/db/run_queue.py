"""Asking for a run: the one place a row is added to ops.run_requests.

Every run starts as a row there, and three components add them: the scheduler for what the files say
changed, the overrides when one is saved or withdrawn, and the UI for a run asked for by hand. None of
the three may import another, so what they share is here, next to the door they all use. What a request
goes through once it is made is the scheduler's (``swish.scheduler.queue``), which has the rules.

``enqueue_news`` and ``enqueue_what_if`` write in one transaction. ``add_news`` and ``add_what_if`` are the
same inside a transaction the caller already holds, so an override and the runs it asks for are saved
together or not at all.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import duckdb

from swish.common import runs
from swish.db import queries
from swish.db.connection import transaction
from swish.db.queries import REQUEST_COLUMNS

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
    "OVERRIDE",
    "REFEREES",
    "REPLACED",
    "REQUEST_COLUMNS",
    "RUNNING",
    "SCHEDULE",
    "SCHEDULER",
    "SCORED",
    "SKIPPED",
    "UI",
    "WAITING",
    "WHAT_IF",
    "Request",
    "add",
    "add_news",
    "add_what_if",
    "enqueue_news",
    "enqueue_what_if",
    "overtaken_by",
    "request_of",
]

# The three scored runs of a game day, and the two other kinds of request.
SCORED = runs.RUNS
NEWS, WHAT_IF = "news", "what_if"

WAITING, RUNNING, DONE, SKIPPED, REPLACED, MISSED, FAILED = (
    "waiting", "running", "done", "skipped", "replaced", "missed", "failed",
)  # fmt: skip

# What causes a news request. LATE follows a scored run that was missed, OVERRIDE an override that
# was saved or withdrawn, and MANUAL is a run asked for by hand.
INJURY_REPORT, LINEUPS, REFEREES, SCHEDULE = "injury_report", "lineups", "referees", "schedule"
FEATURES, MODEL_VERSION, LATE = "features", "model_version", "late"
OVERRIDE, MANUAL = "override", "manual"

# Who asks.
SCHEDULER, UI = "scheduler", "ui"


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


def request_of(row: Sequence[Any]) -> Request:
    """A request from its row, whose first columns are the table's in their order."""
    values = list(row[: len(REQUEST_COLUMNS)])
    values[8] = tuple(values[8] or ())
    return Request(*values)


def add(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    kind: str,
    reason: str | None,
    cutoff_at: datetime,
    due_at: datetime,
    now: datetime,
    requested_by: str,
    *,
    override_ids: Sequence[int] = (),
    base_run_id: str | None = None,
) -> Request:
    """Write a new waiting request. The caller holds the transaction."""
    (request_id,) = db.execute(queries.NEXT_REQUEST_ID).fetchone() or (1,)
    new = Request(
        int(request_id), game_id, kind, reason, cutoff_at, due_at, now, requested_by,
        tuple(override_ids), base_run_id, WAITING, None, None, None,
    )  # fmt: skip
    db.execute(
        queries.INSERT_REQUEST,
        [
            new.request_id, new.game_id, new.kind, new.reason, new.cutoff_at, new.due_at, new.requested_at,
            new.requested_by, list(new.override_ids) or None, new.base_run_id, new.status, None, None, None,
        ],
    )  # fmt: skip
    return new


def overtaken_by(reason: str) -> str:
    """What a news request is told that gave way to a newer one, asked for because of ``reason``."""
    return f"A newer request, for {reason.replace('_', ' ')}, took its place."


def add_news(
    db: duckdb.DuckDBPyConnection, game_id: str, reason: str, now: datetime, requested_by: str = SCHEDULER
) -> Request:
    """Ask for a game to be run again, inside the caller's transaction. A news request already
    waiting for the game is replaced, so a game never has two."""
    db.execute(queries.REPLACE_WAITING_NEWS, [now, overtaken_by(reason), game_id])
    return add(db, game_id, NEWS, reason, now, now, now, requested_by)


def enqueue_news(
    db: duckdb.DuckDBPyConnection, game_id: str, reason: str, now: datetime, requested_by: str = SCHEDULER
) -> Request:
    """Ask for a game to be run again because something it depends on changed. A news request
    already waiting for the game is replaced, so a game never has two."""
    with transaction(db):
        return add_news(db, game_id, reason, now, requested_by)


def add_what_if(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    base_run_id: str,
    cutoff_at: datetime,
    override_ids: Sequence[int],
    now: datetime,
) -> Request:
    """Ask, inside the caller's transaction, for a run to be made again with some draft overrides added to
    its own. ``cutoff_at`` is the cutoff of the run it is compared with, whose data it sees. A game can have
    several of them, and none takes another's place."""
    return add(
        db, game_id, WHAT_IF, None, cutoff_at, now, now, UI, override_ids=override_ids,
        base_run_id=base_run_id,
    )  # fmt: skip


def enqueue_what_if(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    base_run_id: str,
    cutoff_at: datetime,
    override_ids: Sequence[int],
    now: datetime,
) -> Request:
    """Ask for a run to be made again with some draft overrides, already saved, added to its own."""
    with transaction(db):
        return add_what_if(db, game_id, base_run_id, cutoff_at, override_ids, now)
