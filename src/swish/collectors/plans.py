"""Plan files: each day's list of pulls, and the record of every try at them.

A collecting day has two files under the data folder's ``plans``:

    2026-11-19.json             the plan: every pull that should exist for the day, with its due time
    2026-11-19.attempts.jsonl   one line for each try at one of those pulls, added as it happens

Both are plain files, so a pull that must happen at a set minute never waits for the database. The pull
log in the database, ops.pulls, is loaded from them and can be rebuilt from them.

- **A plan only grows.** Planning a day again keeps every pull it already had, with the same pull ID,
  and adds the ones that are new, such as the files of a game that has finished since.
- **Pull IDs** are handed out here, from a counter beside the plans, under a lock. The counter is on the
  drive before the plan that uses its IDs is, so a power cut can't make a later plan use them again.
  When the counter is lost it carries on from the highest ID in any plan or attempts file.
- **Nothing here decides what belongs in a plan** or where a pull stands. The planner does that.
"""

import fcntl
import json
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from swish.archive import Pull
from swish.collectors.errors import CollectorError
from swish.common import Paths, add_lines, json_line, write_whole

PLAN_SUFFIX = ".json"
ATTEMPTS_SUFFIX = ".attempts.jsonl"

# A pull ID as a plan file or an attempts file has it, found without reading the file as JSON.
_PULL_ID = re.compile(rb'"pull_id"\s*:\s*(\d+)')
# When the counter is lost and a plan file is damaged, its highest ID may be lost with it, so this many
# IDs are passed over. The busiest days have about 700 pulls.
_IDS_PASSED_OVER = 10_000


def _in_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("a time must carry its time zone")
    return value.astimezone(UTC)


UtcTime = Annotated[datetime, AfterValidator(_in_utc)]


class PlannedPull(BaseModel):
    """One pull that should exist: what to ask for, why, and when."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # 0 until the plan is written, which is when the pull gets its ID.
    pull_id: Annotated[int, Field(ge=0)] = 0
    # The module in ``sources`` that builds the request and checks the answer.
    collector: str
    source: str
    endpoint: str
    params: dict[str, Any] = {}
    season: str | None = None
    game_date: date | None = None
    game_id: str | None = None
    # What tells this pull from the others of its endpoint and time when it is about no game: the team
    # of a roster. Empty for every other pull.
    item: str | None = None
    label: str | None = None
    # The time the pull is for, such as a report time. Empty when it has no set time.
    slot_at: UtcTime | None = None
    # scheduled, repull, backfill, buy_back or manual.
    reason: str
    # The earliest time to fetch, and the time after which it can't be fetched any more.
    due_at: UtcTime
    expires_at: UtcTime | None = None
    # A saved copy counts for this pull only if it was fetched at or after this time. A second pull of a
    # game sets it, so that the first pull's file doesn't count as the second.
    not_before: UtcTime | None = None
    # A pull made at a set minute. The timed run fetches it on its day. The daily run fetches it only
    # once that day has passed, if it can still be fetched.
    timed: bool = False
    # While the source says it has no such file, the pull is tried again at each of these times. Still
    # not there at the last one, and it is unavailable.
    retry_at: tuple[UtcTime, ...] = ()
    # The wait before a response that failed its check is asked for again. Unset, the daily rule holds.
    retry_turned_down_seconds: float | None = None
    # An odds snapshot the backtests and the scoring use: the morning, afternoon, pre-tip and closing
    # ones. It is never held back to save credits, and a game-line one that was missed is bought back.
    labeled: bool = False

    @property
    def key(self) -> str:
        """What makes this pull itself. Planning a day again finds the pull it already has by this."""
        slot = self.slot_at.isoformat() if self.slot_at is not None else "-"
        return f"{self.source}/{self.endpoint}/{self.game_id or self.item or '-'}/{slot}/{self.reason}"

    def archive_pull(self) -> Pull:
        """The pull as the archive files it."""
        return Pull(
            source=self.source,
            endpoint=self.endpoint,
            params=dict(self.params),
            season=self.season,
            game_date=self.game_date,
            game_id=self.game_id,
            label=self.label,
            slot_at=self.slot_at,
            reason=self.reason,
            pull_id=self.pull_id or None,
        )


class DayPlan(BaseModel):
    """One day's plan file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = 1
    day: date
    written_at: UtcTime
    # True once the plan was made from a schedule fetched on or after the day, with no game still being
    # played. Until then a later run may find more pulls for the day.
    settled: bool = False
    # True once a run found the plan settled and every pull at its final status.
    complete: bool = False
    pulls: tuple[PlannedPull, ...] = ()

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n"


class Attempt(BaseModel):
    """One try at a pull, as one line of the day's attempts file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pull_id: Annotated[int, Field(ge=1)]
    at: UtcTime
    # saved, unchanged, rejected or failed.
    result: str
    # Why it was turned down or failed.
    detail: str = ""
    # The archive file, below the archive folder: the one saved, the one kept under _rejected, or the
    # saved copy the response was the same as.
    path: str | None = None
    file_id: int | None = None
    # Requests made, counting the retries after a failure.
    tries: Annotated[int, Field(ge=1)] = 1
    # The source said it has no such file.
    absent: bool = False
    # What the source charged for the try, for a source that charges. Empty when it didn't say.
    credits: Annotated[int, Field(ge=0)] | None = None


@contextmanager
def _locked(paths: Paths) -> Iterator[None]:
    folder = paths.writable(paths.plans)
    if not folder.is_dir():
        raise CollectorError(f"The folder {folder} doesn't exist. Run `swish doctor` to create it.")
    with paths.plans_lock_file.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def days(paths: Paths) -> list[date]:
    """The days that have a plan file, oldest first."""
    found: list[date] = []
    if not paths.plans.is_dir():
        return found
    for file in paths.plans.glob(f"*{PLAN_SUFFIX}"):
        try:
            found.append(date.fromisoformat(file.name.removesuffix(PLAN_SUFFIX)))
        except ValueError:
            continue
    return sorted(found)


def read_plan(paths: Paths, day: date) -> DayPlan | None:
    """A day's plan, or None if the day has none."""
    file = paths.plan_file(day)
    try:
        return DayPlan.model_validate_json(file.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValidationError) as error:
        raise CollectorError(f"The plan file {file} can't be read: {error}") from error


def _write(paths: Paths, plan: DayPlan) -> None:
    write_whole(paths.writable(paths.plan_file(plan.day)), plan.to_json(), flushed=True)


def _highest_used(paths: Paths) -> int:
    """The highest pull ID in any plan or attempts file, for when the counter is lost.

    The files are searched as text, so one that is damaged still gives the IDs it has left. Its own
    highest may be among what it lost, so then the count goes on well above what was found.
    """
    highest, damaged = 0, False
    for day in days(paths):
        for file in (paths.plan_file(day), paths.attempts_file(day)):
            try:
                found = _PULL_ID.findall(file.read_bytes())
            except FileNotFoundError:
                continue
            highest = max([highest, *map(int, found)])
        try:
            read_plan(paths, day)
        except CollectorError:
            damaged = True
    return highest + _IDS_PASSED_OVER if damaged else highest


def _next_pull_id(paths: Paths, held: Sequence[PlannedPull]) -> int:
    """The next pull ID to hand out. ``held`` are the pulls the day's plan already has: the counter is
    never believed when it is behind them."""
    try:
        counted = int(paths.plans_pull_id_file.read_text().strip())
    except (FileNotFoundError, ValueError):
        counted = _highest_used(paths) + 1
    return max([counted, *(pull.pull_id + 1 for pull in held)])


def merged(
    existing: DayPlan | None, day: date, wanted: Sequence[PlannedPull], settled: bool, now: datetime
) -> DayPlan:
    """The day's plan with the wanted pulls added. Pulls that are new have no ID yet.

    Nothing is written. ``write_plan`` does this and then hands out the IDs.
    """
    held = list(existing.pulls) if existing is not None else []
    known = {pull.key for pull in held}
    new: list[PlannedPull] = []
    for pull in wanted:
        if pull.key not in known:
            known.add(pull.key)
            new.append(pull.model_copy(update={"pull_id": 0}))
    return DayPlan(
        day=day,
        written_at=existing.written_at if existing is not None else now,
        settled=settled or (existing is not None and existing.settled),
        # More pulls means more to do, so the day is open again.
        complete=existing is not None and existing.complete and not new,
        pulls=(*held, *new),
    )


def write_plan(
    paths: Paths, day: date, wanted: Sequence[PlannedPull], settled: bool, now: datetime
) -> DayPlan:
    """Add the wanted pulls to the day's plan file and return the plan. A plan never loses a pull."""
    with _locked(paths):
        existing = read_plan(paths, day)
        plan = merged(existing, day, wanted, settled, now)
        if existing is not None and plan == existing:
            return existing
        next_id = _next_pull_id(paths, plan.pulls)
        pulls: list[PlannedPull] = []
        for pull in plan.pulls:
            if pull.pull_id == 0:
                pull = pull.model_copy(update={"pull_id": next_id})
                next_id += 1
            pulls.append(pull)
        plan = plan.model_copy(update={"pulls": tuple(pulls), "written_at": now})
        # The counter moves first, and is on the drive before the plan is written, so an ID is never
        # handed out twice: not when the plan is never written, and not when the power goes.
        write_whole(paths.writable(paths.plans_pull_id_file), f"{next_id}\n", flushed=True)
        _write(paths, plan)
        return plan


def mark_complete(paths: Paths, looked_at: DayPlan) -> None:
    """Record that a run found a day's plan settled and every pull at its final status. ``looked_at`` is
    the plan as the run read it. If another run has added a pull to the day since, it isn't marked."""
    judged = {pull.pull_id for pull in looked_at.pulls}
    with _locked(paths):
        plan = read_plan(paths, looked_at.day)
        if plan is not None and not plan.complete and all(pull.pull_id in judged for pull in plan.pulls):
            _write(paths, plan.model_copy(update={"complete": True}))


def record_attempt(paths: Paths, day: date, attempt: Attempt) -> None:
    """Add one try to the day's attempts file, and have it on the drive before this returns.

    The archive's files are on the drive when they are saved. A try that wasn't would leave a snapshot
    that was fetched and paid for looking as if nobody had asked, and it would be bought again.
    """
    file = paths.writable(paths.attempts_file(day))
    add_lines(file, json.dumps(attempt.model_dump(mode="json"), ensure_ascii=False) + "\n")


def _attempt_in(line: str) -> Attempt | None:
    """The try a line of an attempts file records, or None."""
    found = json_line(line)
    try:
        return Attempt.model_validate(found) if found is not None else None
    except ValidationError:
        return None


def said_absent(paths: Paths, since: date) -> Iterator[tuple[PlannedPull, Attempt]]:
    """Every try since a day at which a source said it has no such file, with the pull it was for. Such an
    answer leaves no copy in the archive, so these files are the only record of it."""
    for day in days(paths):
        if day < since:
            continue
        told = [each for tries in read_attempts(paths, day).values() for each in tries if each.absent]
        plan = read_plan(paths, day) if told else None
        pulls = {pull.pull_id: pull for pull in plan.pulls} if plan is not None else {}
        yield from ((pulls[each.pull_id], each) for each in told if each.pull_id in pulls)


def read_attempts(paths: Paths, day: date) -> dict[int, list[Attempt]]:
    """Every try at the day's pulls, by pull ID, oldest first."""
    found: dict[int, list[Attempt]] = {}
    try:
        # A line cut short inside a letter of more than one byte is no reason not to read the others.
        text = paths.attempts_file(day).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return found
    for line in text.split("\n"):
        attempt = _attempt_in(line)
        # A line with no whole try in it was cut short. The try is lost, and the pull is tried again.
        if attempt is not None:
            found.setdefault(attempt.pull_id, []).append(attempt)
    return found
