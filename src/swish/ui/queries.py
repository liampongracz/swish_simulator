"""Every query of the pages, and the only SQL in the UI.

Each is a plain function that takes an open connection and gives back rows, and none of them writes.
The pages call them through ``swish.ui.data``, which decides how long to wait for the database and how
long an answer is kept. Streamlit isn't used here, so the queries are tested without it, and a page can
be made again without touching them.

A function named for a page, such as ``health_page``, asks for everything the page shows in one visit.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import duckdb

from swish.common import first_name_first

# The Health page (build step U1).


@dataclass(frozen=True)
class HealthCheck:
    """One item of a day's health summary."""

    check_date: date
    item: str
    # ok, warn or fail.
    status: str
    message: str | None
    # The counts and figures behind the status.
    value: Any
    computed_at: datetime


@dataclass(frozen=True)
class OpenAlert:
    """A problem that is open. Its message says what is wrong and what to do next."""

    alert_id: int
    # now went to the phone, morning waits for the morning message, and log is only written down.
    level: str
    message: str
    job_name: str | None
    target: str | None
    opened_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True)
class JobRun:
    """One try at a job by a lane."""

    run_id: int
    job_name: str
    lane: str
    target: str | None
    due_at: datetime | None
    attempt: int
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    # running, success, partial, failed, skipped or timed_out.
    status: str
    rows_written: int | None
    message: str | None
    code_commit: str | None


@dataclass(frozen=True)
class QueuedRun:
    """One request for a run of a game."""

    request_id: int
    game_id: str
    # Such as BOS at NYK, and None for a game the schedule no longer has.
    game: str | None
    tip_at: datetime | None
    kind: str
    reason: str | None
    due_at: datetime
    requested_at: datetime
    requested_by: str
    # waiting, running, done, skipped, replaced, missed or failed.
    status: str
    run_id: str | None
    finished_at: datetime | None
    message: str | None


@dataclass(frozen=True)
class HeldGame:
    """A game whose newest load stopped at a step."""

    game_id: str
    game_date: date | None
    game: str | None
    step: str
    message: str | None
    started_at: datetime
    # Each check that didn't pass: its name, and what differed.
    failed_checks: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class UnmatchedName:
    """A name on the injury report or in the prop odds that no player was found for."""

    source: str
    # As the source prints it, and first name first as the seed file has it.
    printed: str
    name: str
    # The nearest player, who is never used until a person says so.
    suggested_id: int | None
    suggested_name: str | None


@dataclass(frozen=True)
class PullCount:
    """One source's pulls of one day that came to the same end."""

    source: str
    # pending, done, unchanged, failed, missed or unavailable.
    status: str
    pulls: int
    credits_used: int
    # What the last of them said went wrong, if any did.
    last_error: str | None


@dataclass(frozen=True)
class HealthPage:
    """Everything the Health page reads from the database."""

    checks: list[HealthCheck]
    alerts: list[OpenAlert]
    jobs: list[JobRun]
    queue: list[QueuedRun]
    held: list[HeldGame]
    names: list[UnmatchedName]
    pulls: list[PullCount]


def _parsed(value: Any) -> Any:
    """A JSON column's value. DuckDB gives the text."""
    return json.loads(value) if isinstance(value, str) else value


# The teams of a game as BOS at NYK, for a statement that has joined the game as ``game``.
_GAME = "away.abbreviation || ' at ' || home.abbreviation"
_TEAMS = """
    LEFT JOIN ref.teams AS home ON home.team_id = game.home_team_id
    LEFT JOIN ref.teams AS away ON away.team_id = game.away_team_id
"""

_HEALTH_CHECKS = """
    SELECT check_date, item, status, message, value, computed_at
    FROM ops.health_checks
    WHERE check_date = (SELECT max(check_date) FROM ops.health_checks WHERE check_date <= ?)
    ORDER BY CASE status WHEN 'fail' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, item
"""


def health_checks(db: duckdb.DuckDBPyConnection, check_date: date) -> list[HealthCheck]:
    """The day's health summary, what isn't ok first. Before the morning chain has made the day's, it is
    the newest one before it."""
    return [
        HealthCheck(day, item, status, message, _parsed(value), computed_at)
        for day, item, status, message, value, computed_at in db.execute(
            _HEALTH_CHECKS, [check_date]
        ).fetchall()
    ]


_OPEN_ALERTS = """
    SELECT alert_id, level, message, job_name, target, opened_at, sent_at
    FROM ops.alerts
    WHERE closed_at IS NULL
    ORDER BY CASE level WHEN 'now' THEN 0 WHEN 'morning' THEN 1 ELSE 2 END, opened_at, alert_id
"""


def open_alerts(db: duckdb.DuckDBPyConnection) -> list[OpenAlert]:
    """The problems that are open now: those that went to the phone, then those for the morning. When
    each was last seen is left out, since the database is only told when something else changes."""
    return [OpenAlert(*row) for row in db.execute(_OPEN_ALERTS).fetchall()]


_JOB_RUNS = """
    SELECT run_id, job_name, lane, target, due_at, attempt, trigger, started_at, finished_at, status,
           rows_written, message, code_commit
    FROM ops.job_runs
    WHERE started_at >= ? AND started_at < ?
    ORDER BY started_at DESC, run_id DESC
"""


def todays_job_runs(db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime) -> list[JobRun]:
    """The job runs that started on an Eastern day, newest first."""
    return [JobRun(*row) for row in db.execute(_JOB_RUNS, [day_start, day_end]).fetchall()]


_RUN_QUEUE = f"""
    SELECT request.request_id, request.game_id, {_GAME}, game.tip_at, request.kind, request.reason,
           request.due_at, request.requested_at, request.requested_by, request.status, request.run_id,
           request.finished_at, request.message
    FROM ops.run_requests AS request
    LEFT JOIN core.games AS game USING (game_id)
    {_TEAMS}
    WHERE request.status IN ('waiting', 'running')
       OR (coalesce(request.finished_at, request.requested_at) >= $1
           AND coalesce(request.finished_at, request.requested_at) < $2)
    ORDER BY CASE request.status WHEN 'running' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END,
             CASE WHEN request.status = 'waiting' THEN request.due_at END,
             request.finished_at DESC, request.request_id DESC
"""


def run_queue_status(
    db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime
) -> list[QueuedRun]:
    """What the run queue is on now, what waits in the order it is due, and how the day's other requests
    ended, the last first."""
    return [QueuedRun(*row) for row in db.execute(_RUN_QUEUE, [day_start, day_end]).fetchall()]


_HELD_GAMES = f"""
    SELECT load.game_id, game.game_date, {_GAME}, load.held_at_step, load.message, load.started_at,
           load.checks
    FROM ops.game_loads AS load
    LEFT JOIN core.games AS game USING (game_id)
    {_TEAMS}
    QUALIFY row_number() OVER (PARTITION BY load.game_id ORDER BY load.load_id DESC) = 1
        AND load.held_at_step IS NOT NULL
    ORDER BY game.game_date DESC, load.game_id
"""


def held_games(db: duckdb.DuckDBPyConnection) -> list[HeldGame]:
    """Every game whose newest load stopped at a step, with the checks that didn't pass."""
    return [
        HeldGame(
            game_id,
            game_date,
            game,
            step,
            message,
            started_at,
            tuple((str(one["check"]), one.get("detail")) for one in _parsed(checks) if not one["ok"]),
        )
        for game_id, game_date, game, step, message, started_at, checks in db.execute(_HELD_GAMES).fetchall()
    ]


# A name that means one player on one team and another elsewhere has no player here either, but it is
# matched: match_method is then shared. The names that wait for a person have no method.
_UNMATCHED_NAMES = """
    SELECT name.source, name.source_id, player.player_id, player.full_name
    FROM ref.id_map AS name
    LEFT JOIN ref.players AS player ON player.player_id = try_cast(name.suggested_nba_id AS INTEGER)
    WHERE name.entity_type = 'player' AND name.nba_id IS NULL AND name.match_method IS NULL
    ORDER BY name.source, name.source_id
"""


def unmatched_names(db: duckdb.DuckDBPyConnection) -> list[UnmatchedName]:
    """The names that wait for a person to match them, each with the nearest player. The injury report
    prints the last name first, and the seed file has the first name first."""
    return [
        UnmatchedName(
            source,
            printed,
            first_name_first(printed) if source == "nba_injury" else printed,
            suggested_id,
            suggested_name,
        )
        for source, printed, suggested_id, suggested_name in db.execute(_UNMATCHED_NAMES).fetchall()
    ]


_PULLS = """
    SELECT source, status, count(*), coalesce(sum(credits_used), 0)::BIGINT,
           max_by(last_error, coalesce(finished_at, due_at)) FILTER (WHERE last_error IS NOT NULL)
    FROM ops.pulls
    WHERE due_at >= ? AND due_at < ?
    GROUP BY source, status
    ORDER BY source, status
"""


def pulls_summary(db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime) -> list[PullCount]:
    """The pulls that were due on an Eastern day, counted by source and how they ended."""
    return [PullCount(*row) for row in db.execute(_PULLS, [day_start, day_end]).fetchall()]


def health_page(
    db: duckdb.DuckDBPyConnection, day: date, day_start: datetime, day_end: datetime
) -> HealthPage:
    """Everything the Health page reads for a day, in one visit."""
    return HealthPage(
        checks=health_checks(db, day),
        alerts=open_alerts(db),
        jobs=todays_job_runs(db, day_start, day_end),
        queue=run_queue_status(db, day_start, day_end),
        held=held_games(db),
        names=unmatched_names(db),
        pulls=pulls_summary(db, day_start, day_end),
    )
