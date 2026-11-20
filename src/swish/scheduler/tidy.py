"""The weekly tidy step: delete what has had its time, and check a sample of the archive.

- **Job logs** are kept for 30 days. Each day's folder under ``logs`` is deleted whole once it is older.
- **Weekly exports** beyond the newest eight are deleted, here and in the backup.
- **A sample of archive files** is compared with the hashes written down when they were saved. A file
  that no longer matches is a failed step, and the alert names how many.

What-if runs older than a week, and their draft overrides, are deleted here once projections exist.
"""

import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from swish.archive import check_files
from swish.common import EASTERN, Runtime
from swish.scheduler import backup


@dataclass(frozen=True)
class Tidied:
    log_days_deleted: int = 0
    exports_deleted: int = 0
    files_checked: int = 0
    problems: list[str] = field(default_factory=list)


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


def tidy(runtime: Runtime, now: datetime) -> Tidied:
    paths = runtime.paths
    days = old_log_days(runtime, now)
    for day in days:
        shutil.rmtree(paths.writable(paths.logs / day.isoformat()))
    exports = backup.prune_exports(runtime)
    sample = runtime.settings.jobs.tidy.check_files
    report = check_files(paths, sample=sample) if sample else None
    return Tidied(
        log_days_deleted=len(days),
        exports_deleted=exports,
        files_checked=report.hashed if report else 0,
        problems=list(report.problems) if report else [],
    )
