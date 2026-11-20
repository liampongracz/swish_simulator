"""What a command tells the scheduler about its own run.

A lane runs each job's command and knows only whether it ended well. A command that has more to say,
such as how many files it fetched, says it with ``report_run``. Typed by hand, outside a lane, the call
does nothing.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class JobReport:
    """What one run of a job said about itself."""

    # Rows loaded or files fetched. A job due every minute is logged only when this is above zero,
    # or it failed, so a minute with nothing to do leaves no line.
    rows: int | None = None
    message: str | None = None
    # The job finished, and part of its work was held back or left for later.
    partial: bool = False


_current: ContextVar[JobReport | None] = ContextVar("swish_job_report", default=None)


def report_run(rows: int | None = None, message: str | None = None, partial: bool = False) -> None:
    """Tell the lane running this command what it did. Calls add up: rows are summed."""
    report = _current.get()
    if report is None:
        return
    if rows is not None:
        report.rows = (report.rows or 0) + rows
    if message is not None:
        report.message = message
    report.partial = report.partial or partial


@contextmanager
def collecting_report() -> Iterator[JobReport]:
    """Used by a lane around one job: gives the report the job's command fills in."""
    report = JobReport()
    token = _current.set(report)
    try:
        yield report
    finally:
        _current.reset(token)
