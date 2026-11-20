"""The pull log: fills ops.pulls from the plan files and their attempts files.

The planner and the fetcher never touch the database. They write plan files and add lines to attempts
files, and ``load`` turns those into rows in short visits. A row's status is worked out afresh from the
files each time, so the log can be rebuilt from nothing and always agrees with the plans.
"""

import json
from collections.abc import Iterable
from datetime import date, datetime
from itertools import batched
from typing import Any

from swish.collectors import planner, plans, queries
from swish.collectors.planner import Standing
from swish.collectors.plans import PlannedPull
from swish.common import DailySettings, Paths
from swish.db import transaction, visit

# Rows written in one visit to the database. A visit stays short, so other jobs are never kept waiting.
BATCH_ROWS = 500


def row_of(pull: PlannedPull, standing: Standing) -> tuple[Any, ...]:
    """One row of the pull log, in the order ``queries.upsert_pulls`` expects."""
    return (
        pull.pull_id,
        pull.source,
        pull.endpoint,
        json.dumps(pull.params, sort_keys=True),
        pull.game_id,
        pull.slot_at,
        pull.reason,
        pull.due_at,
        pull.expires_at,
        standing.status.value,
        standing.attempts,
        standing.last_error,
        standing.finished_at,
        standing.credits,
    )


def load(paths: Paths, rules: DailySettings, now: datetime, days: Iterable[date] | None = None) -> int:
    """Bring the pull log up to date for the given days, or for every day with a plan.

    Returns the number of pulls written. Safe to run at any time and as often as you like.
    """
    rows: list[tuple[Any, ...]] = []
    for day in sorted(set(days)) if days is not None else plans.days(paths):
        plan = plans.read_plan(paths, day)
        if plan is None:
            continue
        standings = planner.standings(paths, plan, rules, now)
        rows.extend(row_of(pull, standings[pull.key]) for pull in plan.pulls if pull.pull_id)
    for batch in batched(rows, BATCH_ROWS):
        values = [value for row in batch for value in row]
        with visit(paths) as db, transaction(db):
            db.execute(queries.upsert_pulls(len(batch)), values)
    return len(rows)


def _mark(paths: Paths, day: date) -> list[int]:
    """How a day's two files stand: the size and the time of the last change of each."""
    mark: list[int] = []
    for file in (paths.plan_file(day), paths.attempts_file(day)):
        try:
            found = file.stat()
            mark += [found.st_size, found.st_mtime_ns]
        except FileNotFoundError:
            mark += [0, 0]
    return mark


def load_changed(paths: Paths, rules: DailySettings, now: datetime) -> int:
    """Bring the pull log up to date for the days whose plan or attempts file has changed since the
    last time this ran. Returns the number of pulls written.

    This is the load to run every minute: on most minutes nothing has changed and the database is not
    opened. A pull whose status changes only because time passed, such as one that was missed, is
    picked up by the next full ``load``, which the daily run makes each morning.
    """
    try:
        seen = json.loads(paths.plans_loaded_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    # The files are looked at before they are read, so a line added meanwhile is loaded next time.
    marks = {day.isoformat(): _mark(paths, day) for day in plans.days(paths)}
    changed = [date.fromisoformat(day) for day, mark in marks.items() if seen.get(day) != mark]
    if not changed:
        return 0
    written = load(paths, rules, now, changed)
    file = paths.writable(paths.plans_loaded_file)
    file.write_text(json.dumps(marks), encoding="utf-8")
    return written
