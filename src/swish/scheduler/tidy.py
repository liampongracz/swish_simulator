"""The weekly tidy step: delete what has had its time, and check the archive and the list of its files.

- **Job logs** are kept for 30 days. Each day's folder under ``logs`` is deleted whole once it is older.
- **Weekly exports** beyond the newest eight are deleted, here and in the backup.
- **A sample of archive files** is compared with the hashes written down when they were saved. A file
  that no longer matches is a failed step, and the alert names how many.
- **A saved file that isn't in the database's list** is added to it, so that it is parsed. A save that is
  killed at its last step leaves one. The files such a save was still writing are deleted.
- **What-if runs** older than a week are deleted, with the draft overrides of that age.
- **News runs** older than two days are deleted once their game has tipped or has been run again.
  A news run is there to show what is current, and the run that follows it does that. One that failed
  its checks shows nothing, so it takes no run's place. The three scored runs of a game are kept: they
  are what live scoring counts.

A run that is deleted loses its folder of simulated games. Its row in output.projection_runs stays,
with no path, and so do its projections and its edges.
"""

import shutil
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path

from swish.archive import Archive, check_files, read_companion, sync
from swish.common import EASTERN, Paths, Runtime
from swish.db import transaction, visit
from swish.scheduler import backup, queries
from swish.simulator import RunRecord, SimulatorError, read_record
from swish.simulator.record import LIVE, WHAT_IF


@dataclass(frozen=True)
class Tidied:
    log_days_deleted: int = 0
    exports_deleted: int = 0
    files_checked: int = 0
    # What is wrong in the archive, and each folder that should have gone and couldn't be deleted.
    problems: list[str] = field(default_factory=list)
    runs_deleted: int = 0
    drafts_deleted: int = 0
    # Archive files that the database's list lacked and now has.
    files_listed: int = 0
    unfinished_deleted: int = 0


def old_log_days(runtime: Runtime, now: datetime) -> list[date]:
    """The days whose folder of job logs has had its time, oldest first."""
    keep = timedelta(days=runtime.settings.jobs.tidy.keep_logs_days)
    today = now.astimezone(EASTERN).date()
    found = []
    logs = runtime.paths.logs
    for folder in logs.iterdir() if logs.is_dir() else ():
        try:
            day = date.fromisoformat(folder.name)
        except ValueError:
            # Only the dated folders are the tidy step's to delete. cron.log and the rest stay.
            continue
        if folder.is_dir() and today - day > keep:
            found.append(day)
    return sorted(found)


def _kept_runs(runtime: Runtime) -> list[tuple[Path, RunRecord]]:
    """Every run kept under ``runs``, with its record. A folder with no record that can be read is
    left alone: it is a run being written, or something a person put there."""
    runs = runtime.paths.runs
    found = []
    for folder in sorted(runs.glob("*/*")) if runs.is_dir() else ():
        if not folder.is_dir():
            continue
        try:
            found.append((folder, read_record(folder)))
        except (SimulatorError, ValueError, KeyError, TypeError):
            continue
    return found


def old_runs(
    runtime: Runtime,
    now: datetime,
    to_play: set[str],
    passed: set[str],
) -> list[tuple[Path, RunRecord]]:
    """The kept runs that have had their time: a what-if run older than a week, and a news run
    older than two days whose game isn't in ``to_play``, the games still to tip, or has a later live
    run. A news run that a what-if run still kept is compared with stays.

    ``passed`` are the live runs the database has as priced and past every check. Only one of those
    counts as a later run: until there is one, each new snapshot of the odds is priced against the run
    before it, from the games in its folder. The folder's own record doesn't tell, since a run can pass
    its checks there and fail the pricer's."""
    rules = runtime.settings.jobs.tidy
    kept = _kept_runs(runtime)
    what_if_before = now - timedelta(days=rules.keep_what_if_days)
    news_before = now - timedelta(days=rules.keep_news_days)
    newest_live: dict[str, datetime] = {}
    for _, record in kept:
        if record.run_type == LIVE and record.run_id in passed:
            newest_live[record.game_id] = max(record.run_at, newest_live.get(record.game_id, record.run_at))
    compared_with = {
        record.base_run_id
        for _, record in kept
        if record.run_type == WHAT_IF and record.run_at >= what_if_before and record.base_run_id
    }
    old = []
    for folder, record in kept:
        if record.run_type == WHAT_IF and record.run_at < what_if_before:
            old.append((folder, record))
        elif record.run_type == LIVE and record.cutoff_label is None and record.run_at < news_before:
            run_again = newest_live.get(record.game_id, record.run_at) > record.run_at
            if (run_again or record.game_id not in to_play) and record.run_id not in compared_with:
                old.append((folder, record))
    return old


def _delete_folder(paths: Paths, folder: Path) -> str | None:
    """Delete a folder and all that is in it. Gives what went wrong, or None. One that is already gone
    is as good as deleted. One that can't be deleted stops nothing else, and next week's step finds it
    again."""
    try:
        shutil.rmtree(paths.writable(folder))
    except FileNotFoundError:
        if folder.exists():
            return f"{folder} changed while it was being deleted, and some of it is still there."
    except OSError as error:
        return f"{folder} couldn't be deleted: {error.strerror or error}"
    return None


def _delete_runs(runtime: Runtime, now: datetime) -> tuple[int, int, list[str]]:
    """Delete the runs that have had their time and the old draft overrides. Gives how many of each,
    and what went wrong."""
    paths = runtime.paths
    if not paths.database_file.exists():
        # A setup with no database yet has no runs and no overrides.
        return 0, 0, []
    before = now - timedelta(days=runtime.settings.jobs.tidy.keep_what_if_days)
    with visit(paths) as db:
        to_play = {str(game_id) for (game_id,) in db.execute(queries.GAMES_TO_PLAY, [now]).fetchall()}
        passed = {str(run_id) for (run_id,) in db.execute(queries.LIVE_RUNS_THAT_PASSED).fetchall()}
    # Between the visits: a season has thousands of kept runs, and the record of each is read. A run made
    # meanwhile is a new one, so it is never among the old.
    old = old_runs(runtime, now, to_play, passed)
    with visit(paths) as db, transaction(db):
        # The rows first: a run with a path and no folder couldn't be priced again.
        db.execute(queries.FORGET_RUN_FOLDERS, [[record.run_id for _, record in old]])
        (drafts,) = db.execute(queries.COUNT_OLD_DRAFTS, [before]).fetchone() or (0,)
        db.execute(queries.DELETE_OLD_DRAFTS, [before])
    problems = []
    for folder, _ in old:
        if (problem := _delete_folder(paths, folder)) is not None:
            problems.append(problem)
            continue
        # A game's folder goes with its last run. One that isn't empty stays, as it does when a run is
        # kept in it at this moment.
        with suppress(OSError):
            paths.writable(folder.parent).rmdir()
    return len(old) - len(problems), int(drafts), problems


def tidy(runtime: Runtime, now: datetime) -> Tidied:
    paths = runtime.paths
    days = old_log_days(runtime, now)
    left = [
        problem
        for day in days
        if (problem := _delete_folder(paths, paths.logs / day.isoformat())) is not None
    ]
    log_days = len(days) - len(left)
    runs_deleted, drafts_deleted, runs_left = _delete_runs(runtime, now)
    exports = backup.prune_exports(runtime)
    sample = runtime.settings.jobs.tidy.check_files
    # The check and the list both read every companion, and need to only once between them.
    read = cache(read_companion)
    report = check_files(paths, sample=sample, read=read) if sample else None
    problems = [*left, *runs_left, *(report.problems if report else [])]
    listed = 0
    # In dev the archive of record is live's, and `swish archive sync` reads it when a person asks.
    if paths.keeps_the_record and paths.database_file.exists():
        found = sync(paths, read=read)
        listed = found.added
        # Some of what is wrong is found by both, in the same words.
        problems = list(dict.fromkeys([*problems, *found.wrong]))
    return Tidied(
        log_days_deleted=log_days,
        exports_deleted=exports,
        files_checked=report.hashed if report else 0,
        problems=problems,
        runs_deleted=runs_deleted,
        drafts_deleted=drafts_deleted,
        files_listed=listed,
        unfinished_deleted=Archive(paths).clear_stale_staging(),
    )
