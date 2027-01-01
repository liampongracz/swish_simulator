"""The pull log: fills ops.pulls from the plan files and their attempts files.

The planner and the fetcher never touch the database. They write plan files and add lines to attempts
files, and ``load`` turns those into rows in short visits. A row's status is worked out afresh from the
files each time, so the log can be rebuilt from nothing and always agrees with the plans.

A pull ID belongs to one pull for good. If two pulls ever carry the same one, the log keeps the first,
and ``load`` says which days hold them by failing, once everything else is loaded. Without that, the
second pull's status would quietly replace the first's.
"""

import json
from collections.abc import Iterable
from datetime import UTC, date, datetime
from itertools import batched
from typing import Any

from swish.collectors import planner, plans, queries
from swish.collectors.errors import CollectorError
from swish.collectors.planner import Standing
from swish.collectors.plans import PlannedPull
from swish.common import DailySettings, Paths
from swish.db import transaction, visit

# Rows written in one visit to the database. A visit stays short, so other jobs are never kept waiting.
BATCH_ROWS = 500
# How many pulls that share an ID with another are named in the error.
_NAMED_AT_MOST = 5

# What tells one pull from another that carries the same ID: its source, endpoint, game, reason and due time.
_Who = tuple[str, str, str | None, str, datetime]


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


def _who(pull: PlannedPull) -> _Who:
    return (pull.source, pull.endpoint, pull.game_id, pull.reason, pull.due_at.astimezone(UTC))


def load(paths: Paths, rules: DailySettings, now: datetime, days: Iterable[date] | None = None) -> int:
    """Bring the pull log up to date for the given days, or for every day with a plan.

    Returns the number of pulls written. Safe to run at any time and as often as you like. Raises
    CollectorError, after loading the rest, when a pull carries the ID of another one.
    """
    rows: dict[int, tuple[Any, ...]] = {}
    planned: dict[int, tuple[date, PlannedPull]] = {}
    clashes: list[str] = []
    for day in sorted(set(days)) if days is not None else plans.days(paths):
        plan = plans.read_plan(paths, day)
        if plan is None:
            continue
        standings = planner.standings(paths, plan, rules, now)
        for pull in plan.pulls:
            if not pull.pull_id:
                continue
            if pull.pull_id in rows:
                first_day, first = planned[pull.pull_id]
                clashes.append(
                    f"pull {pull.pull_id} is {first.endpoint} in the plan of {first_day} and "
                    f"{pull.endpoint} in the plan of {day}"
                )
                continue
            rows[pull.pull_id] = row_of(pull, standings[pull.key])
            planned[pull.pull_id] = (day, pull)
    written = 0
    for batch in batched(rows, BATCH_ROWS):
        with visit(paths) as db, transaction(db):
            held = {
                pull_id: (source, endpoint, game_id, reason, due_at.astimezone(UTC))
                for pull_id, source, endpoint, game_id, reason, due_at in db.execute(
                    queries.pulls_held(len(batch)), list(batch)
                ).fetchall()
            }
            kept = []
            for pull_id in batch:
                day, pull = planned[pull_id]
                if held.get(pull_id, _who(pull)) != _who(pull):
                    clashes.append(
                        f"pull {pull_id} is {held[pull_id][1]}, due {held[pull_id][4]:%Y-%m-%d %H:%M} UTC, "
                        f"in the pull log and {pull.endpoint} in the plan of {day}"
                    )
                    continue
                kept.append(rows[pull_id])
            if kept:
                db.execute(queries.upsert_pulls(len(kept)), [value for row in kept for value in row])
            written += len(kept)
    if clashes:
        more = len(clashes) - _NAMED_AT_MOST
        raise CollectorError(
            "Two pulls carry the same pull ID, so the later one of each pair isn't in the pull log: "
            + "; ".join(clashes[:_NAMED_AT_MOST])
            + (f"; and {more} more" if more > 0 else "")
            + ". Everything else is loaded."
        )
    return written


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
