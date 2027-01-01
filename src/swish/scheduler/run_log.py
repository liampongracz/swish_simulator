"""The run log as the lanes write it: one line when a job starts and one when it ends.

The lines go to plain files under the data folder's ``state/job_runs``, one file for each Eastern day
and lane:

    2026-11-19.bulk.jsonl

A lane decides what is due from these files alone, so the fetch lane never opens the database and no
lane waits for it. The database's copy, ops.job_runs, is loaded from the files and can be rebuilt from
them.

- **A start without a finish** is a job that is running, or one whose lane was killed part way. The
  lane's next start, which holds the lane's lock, knows it is the second and closes the run as failed.
- **Run IDs** are handed out here, from a counter beside the files, under a lock.
- **Nothing here decides what is due.** ``due.py`` does that.
"""

import fcntl
import json
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from swish.common import EASTERN, Lane, Paths, SwishError, write_whole

Trigger = Literal["schedule", "catch_up", "retry", "manual"]
Status = Literal["running", "success", "partial", "failed", "skipped", "timed_out"]

# The statuses that mean the work is done, so the job isn't due again and the jobs that wait can start.
DONE: frozenset[str] = frozenset({"success", "partial"})
# The statuses that mean a try was made and the work is not done.
FAILED: frozenset[str] = frozenset({"failed", "timed_out"})

_SUFFIX = ".jsonl"


class RunLogError(SwishError):
    """A run log file can't be read."""


def _in_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("a time must carry its time zone")
    return value.astimezone(UTC)


UtcTime = Annotated[datetime, AfterValidator(_in_utc)]


class Started(BaseModel):
    """The line a lane writes as it starts a job."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["start"] = "start"
    run_id: Annotated[int, Field(ge=1)]
    job_name: str
    lane: Lane
    # The day a daily job is run for. Empty for a job due every minute.
    target: date | None = None
    # Empty for a job started by hand.
    due_at: UtcTime | None = None
    # 1 for the first try at this job and target, 2 for the second, and so on.
    attempt: Annotated[int, Field(ge=1)] = 1
    trigger: Trigger
    started_at: UtcTime
    code_commit: str | None = None
    # Below the data folder, such as logs/2026-11-19/morning_chain.collect-41.log.
    log_path: str | None = None
    pid: int | None = None


class Finished(BaseModel):
    """The line written when the job ends, or when a later start finds that it never did."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["finish"] = "finish"
    run_id: Annotated[int, Field(ge=1)]
    finished_at: UtcTime
    status: Status
    rows_written: int | None = None
    message: str | None = None
    # The lane was killed while the job ran. The job did nothing wrong, so it is tried again at the
    # lane's next start with no wait.
    interrupted: bool = False


_LINE: TypeAdapter[Started | Finished] = TypeAdapter(
    Annotated[Started | Finished, Field(discriminator="kind")]
)


@dataclass(frozen=True)
class Run:
    """One run of a job: its start line, with its finish line once there is one."""

    run_id: int
    job_name: str
    lane: Lane
    target: date | None
    due_at: datetime | None
    attempt: int
    trigger: Trigger
    started_at: datetime
    finished_at: datetime | None
    status: Status
    rows_written: int | None
    message: str | None
    code_commit: str | None
    log_path: str | None
    interrupted: bool = False
    # The file its lines are in, which is where its finish line goes.
    file: Path | None = None

    @property
    def done(self) -> bool:
        return self.status in DONE

    @property
    def failed(self) -> bool:
        return self.status in FAILED


def _run_of(start: Started, file: Path) -> Run:
    return Run(
        run_id=start.run_id,
        job_name=start.job_name,
        lane=start.lane,
        target=start.target,
        due_at=start.due_at,
        attempt=start.attempt,
        trigger=start.trigger,
        started_at=start.started_at,
        finished_at=None,
        status="running",
        rows_written=None,
        message=None,
        code_commit=start.code_commit,
        log_path=start.log_path,
        file=file,
    )


def _finished(run: Run, finish: Finished) -> Run:
    return replace(
        run,
        finished_at=finish.finished_at,
        status=finish.status,
        rows_written=finish.rows_written,
        message=finish.message,
        interrupted=finish.interrupted,
    )


@contextmanager
def _locked(paths: Paths) -> Iterator[None]:
    file = paths.writable(paths.job_runs_lock_file)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _append(file: Path, line: Started | Finished) -> None:
    """Add one whole line, so two lanes writing at once never mix theirs."""
    text = json.dumps(line.model_dump(mode="json"), ensure_ascii=False) + "\n"
    handle = os.open(file, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        # Half a line left by a program that lost power is ended first, so this line stands alone.
        size = os.fstat(handle).st_size
        if size and os.pread(handle, 1, size - 1) != b"\n":
            text = "\n" + text
        # A write to a drive that is nearly full may take only part of what it is given.
        left = text.encode("utf-8")
        while left:
            left = left[os.write(handle, left) :]
    finally:
        os.close(handle)


def _day_of(file: Path) -> date | None:
    try:
        return date.fromisoformat(file.name.split(".", 1)[0])
    except ValueError:
        return None


def files(paths: Paths, since: date | None = None) -> list[Path]:
    """The run log's files, oldest day first, from the day ``since`` on."""
    if not paths.job_runs.is_dir():
        return []
    found: list[tuple[date, str, Path]] = []
    for file in paths.job_runs.glob(f"*{_SUFFIX}"):
        day = _day_of(file)
        if day is not None and (since is None or day >= since):
            found.append((day, file.name, file))
    return [file for _, _, file in sorted(found)]


def read_file(file: Path, unreadable: list[str] | None = None) -> list[Run]:
    """The runs in one file, each with its end if the file has one.

    A line that can't be read is passed over, and described in ``unreadable`` if a list is given. A
    laptop that loses power can leave half a line behind, and that must not stop every lane: the run
    it belonged to simply has no end, and is closed like any other that was cut short.
    """
    runs: dict[int, Run] = {}
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            line = _LINE.validate_json(raw)
        except ValidationError:
            if unreadable is not None:
                unreadable.append(f"{file}, line {number}")
            continue
        if isinstance(line, Started):
            runs[line.run_id] = _run_of(line, file)
        elif line.run_id in runs and runs[line.run_id].status == "running":
            # The first finish line stands. A lane that ended itself at its time limit may have written
            # one a moment before the next start closed the run.
            runs[line.run_id] = _finished(runs[line.run_id], line)
    return list(runs.values())


def read(paths: Paths, since: date | None = None, unreadable: list[str] | None = None) -> list[Run]:
    """Every run that started on the day ``since`` or later, in the order they started."""
    runs: list[Run] = []
    for file in files(paths, since):
        runs.extend(read_file(file, unreadable))
    return sorted(runs, key=lambda run: (run.started_at, run.run_id))


def last_file(paths: Paths, lane: Lane) -> Path | None:
    """The newest file a lane has written to, however old it is."""
    mine = [file for file in files(paths) if file.name.endswith(f".{lane}{_SUFFIX}")]
    return mine[-1] if mine else None


def first_day(paths: Paths, today: date, record: bool = True) -> date:
    """The day the lanes first started here, which is today if this is that first start.

    A daily job is never caught up for a day before it, so a new setup doesn't begin by running a
    week of mornings that never happened. A program that only looks passes ``record=False``.
    """
    try:
        return date.fromisoformat(paths.job_runs_first_day_file.read_text().strip())
    except (FileNotFoundError, ValueError):
        if record:
            # Whole or not at all: half a date would make a later day the first, and the days between
            # would never be caught up.
            write_whole(paths.writable(paths.job_runs_first_day_file), f"{today.isoformat()}\n")
        return today


def _next_run_id(paths: Paths) -> int:
    try:
        return int(paths.job_runs_id_file.read_text().strip())
    except (FileNotFoundError, ValueError):
        # The counter is lost, so it carries on from the files themselves.
        return max((run.run_id for run in read(paths)), default=0) + 1


def start(
    paths: Paths,
    *,
    job_name: str,
    lane: Lane,
    target: date | None,
    due_at: datetime | None,
    attempt: int,
    trigger: Trigger,
    started_at: datetime,
    code_commit: str | None,
    with_log: bool = True,
) -> Run:
    """Take the next run ID and write the run's start line."""
    day = started_at.astimezone(EASTERN).date()
    with _locked(paths):
        run_id = _next_run_id(paths)
        # The counter moves first, and is on the drive before the ID is used. So an ID is never handed out
        # twice, even if the line is not written or the Mac loses power: a counter that fell behind would
        # give one run's row in the database another run's end.
        write_whole(paths.writable(paths.job_runs_id_file), f"{run_id + 1}\n", flushed=True)
    log_path = None
    if with_log:
        log_path = str(paths.job_log_file(day, job_name, run_id).relative_to(paths.data))
    line = Started(
        run_id=run_id,
        job_name=job_name,
        lane=lane,
        target=target,
        due_at=due_at,
        attempt=attempt,
        trigger=trigger,
        started_at=started_at,
        code_commit=code_commit,
        log_path=log_path,
        pid=os.getpid(),
    )
    file = paths.writable(paths.job_runs_file(day, lane))
    _append(file, line)
    return _run_of(line, file)


def finish(
    run: Run,
    *,
    finished_at: datetime,
    status: Status,
    rows_written: int | None = None,
    message: str | None = None,
    interrupted: bool = False,
) -> Run:
    """Write the run's finish line, in the file its start line is in."""
    if run.file is None:
        raise RunLogError(f"Run {run.run_id} of {run.job_name} has no file to write its end to.")
    line = Finished(
        run_id=run.run_id,
        finished_at=finished_at,
        status=status,
        rows_written=rows_written,
        message=message,
        interrupted=interrupted,
    )
    _append(run.file, line)
    return _finished(run, line)


def close_unfinished(runs: Iterable[Run], lane: Lane, now: datetime) -> list[Run]:
    """Close every run of this lane that never ended. Call it only while holding the lane's lock.

    The lock means no other start of the lane is alive, so a run still marked as running belongs to a
    lane that was killed.
    """
    closed: list[Run] = []
    for run in runs:
        if run.lane == lane and run.status == "running":
            closed.append(
                finish(
                    run,
                    finished_at=now,
                    status="failed",
                    message="The lane ended before the job finished.",
                    interrupted=True,
                )
            )
    return closed
