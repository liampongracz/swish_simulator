"""The database's copy of the run log: fills ops.job_runs from the files the lanes write.

The lanes never wait for the database. They add lines to files under ``state/job_runs``, and ``load``
turns those into rows in short visits. Only files that have grown since the last load are read again,
so the load that runs every minute usually has nothing to do. The table can be emptied and rebuilt from
the files at any time.
"""

import json
import logging
from itertools import batched
from typing import Any

from swish.common import Paths, write_whole
from swish.db import transaction, visit
from swish.scheduler import queries, run_log
from swish.scheduler.run_log import Run

log = logging.getLogger(__name__)

# Rows written in one visit to the database. A visit stays short, so other jobs are never kept waiting.
BATCH_ROWS = 500


def row_of(run: Run) -> tuple[Any, ...]:
    """One row of the run log, in the order ``queries.upsert_job_runs`` expects."""
    return (
        run.run_id,
        run.job_name,
        run.lane,
        run.target.isoformat() if run.target is not None else None,
        run.due_at,
        run.attempt,
        run.trigger,
        run.started_at,
        run.finished_at,
        run.status,
        run.rows_written,
        run.message,
        run.code_commit,
        run.log_path,
    )


def _sizes_loaded(paths: Paths) -> dict[str, int]:
    try:
        record = json.loads(paths.job_runs_loaded_file.read_text(encoding="utf-8"))
        return {str(name): int(size) for name, size in record.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def load(paths: Paths, everything: bool = False) -> int:
    """Bring ops.job_runs up to date with the files. Returns the number of runs written.

    Safe to run at any time and as often as you like. With ``everything``, every file is read again,
    which rebuilds a table that was emptied.
    """
    loaded = {} if everything else _sizes_loaded(paths)
    sizes: dict[str, int] = {}
    runs: list[Run] = []
    for file in run_log.files(paths):
        # The size is read first. Lines added while the file is read are then loaded next time.
        size = file.stat().st_size
        sizes[file.name] = size
        if loaded.get(file.name) != size:
            runs.extend(run_log.read_file(file))
    newest: dict[int, Run] = {}
    for run in sorted(runs, key=lambda run: run.started_at):
        if run.run_id in newest:
            log.warning("Two runs in the run log have the ID %d. The later one is kept.", run.run_id)
        newest[run.run_id] = run
    # One statement can't write a row twice, and the whole load would fail each minute until a person came.
    runs = list(newest.values())
    for batch in batched(runs, BATCH_ROWS):
        values = [value for run in batch for value in row_of(run)]
        with visit(paths) as db, transaction(db):
            db.execute(queries.upsert_job_runs(len(batch)), values)
    # A file whose new lines can't be read gives no run, and is still written down as read.
    if everything or sizes != loaded:
        write_whole(paths.writable(paths.job_runs_loaded_file), json.dumps(sizes, indent=1) + "\n")
    return len(runs)
