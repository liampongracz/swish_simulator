"""The injury report backfill: the reports of past seasons, which the NBA still serves.

The model of who plays is fitted on what past reports said against who then played, and a backtest
needs the report a run would have had at its cutoff. So the backfill fetches the same reports the live
collectors do, the ones between the two times of day in the settings, for every day of a season.

- **Which days.** From the day before a season's first game, since teams file the day before they
  play, to the day of its last. A day whose own plan holds injury pulls was collected live, and a day
  that isn't over yet still will be. The backfill leaves both alone.
- **Which reports.** One an hour until December 22, 2025, when the NBA went to one every 15 minutes.
- **The archive is the record.** A report is done when the archive holds it, however it got there, so
  the backfill keeps no plan files. It can be stopped at any moment and run again.
- **A report the NBA doesn't have**, as on the days of the All-Star break, is written to a small log
  beside the host state files and not asked for again.
- **Refused is not the same as not there.** The host answers 403 for a report it doesn't have, which
  is also how such a host turns a computer away. So when a whole day comes back as not there, a report
  that was saved earlier is asked for once more. If the host says it doesn't have that one either, it
  is refusing this computer: the run ends, and nothing of that day is written to the log.
- **Failures.** A request that gets no usable answer is left for the next run, and the next request
  waits a few seconds. The run ends after five of them in a row, and after three answers in a row that
  aren't reports.

Nothing here prints. ``swish collect backfill injuries`` does that.
"""

import json
import os
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import StrEnum

from swish.archive import saved_on
from swish.collectors import planner, plans
from swish.collectors.fetcher import Fetcher, Outcome, Result
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import injuries, nba
from swish.collectors.sources.schedule import Schedule
from swish.common import Clock, DailySettings, Paths, TimedSettings

# The run ends after this many requests in a row that got no usable answer,
_MOST_FAILED = 5
# and after this many answers in a row that aren't reports.
_MOST_TURNED_DOWN = 3
# After a request that got no usable answer, the next one waits this long.
_AFTER_A_FAILURE_SECONDS = 5.0
# What a report weighs on disk, for an estimate. The live ones are 95 to 103 kilobytes.
REPORT_BYTES = 96_000

# What makes a report itself: its day, and its time as its name has it.
_Key = tuple[date, str]


class Where(StrEnum):
    """Where one report stands."""

    TO_FETCH = "to fetch"
    SAVED = "saved"
    # The NBA said it has no report for that time.
    NOT_THERE = "not there"


class Ended(StrEnum):
    """Why a run ended before every report was asked for."""

    FAILED = "failed"
    TURNED_DOWN = "turned_down"
    REFUSED = "refused"


@dataclass(frozen=True)
class Ask:
    """One past report, and where it stands."""

    pull: PlannedPull
    where: Where


@dataclass(frozen=True)
class DayWork:
    """One day's reports."""

    season: str
    day: date
    asks: tuple[Ask, ...] = ()

    @property
    def to_fetch(self) -> list[Ask]:
        return [ask for ask in self.asks if ask.where is Where.TO_FETCH]


@dataclass
class DayFetched:
    """What fetching one day came to."""

    work: DayWork
    # How the day's requests ended: saved, not there, turned down or failed.
    results: Counter[str] = field(default_factory=Counter)
    # The day came back as not there and no saved report was at hand to check the host with, so
    # nothing was written to the log and a later run asks again.
    unchecked: bool = False


@dataclass
class Report:
    """What one run of the backfill found and did."""

    # Every day's reports as they stood before the run.
    survey: list[DayWork]
    # Days left out because the live collectors had them, or because they aren't over.
    left_to_live: list[date] = field(default_factory=list)
    fetched: list[DayFetched] = field(default_factory=list)
    ended: Ended | None = None
    ended_at: date | None = None
    problem: str | None = None


class _StopError(Exception):
    """Raised from inside a day to end the run."""

    def __init__(self, why: Ended, problem: str) -> None:
        super().__init__(problem)
        self.why = why
        self.problem = problem
        # What the day had come to when the run ended.
        self.fetched: DayFetched | None = None


def _key_of(pull: PlannedPull) -> _Key:
    assert pull.game_date is not None
    return (pull.game_date, str(pull.params.get("report", "")))


def _read_log(paths: Paths) -> set[_Key]:
    found: set[_Key] = set()
    try:
        lines = paths.injury_backfill_log.read_text().splitlines()
    except FileNotFoundError:
        return found
    for line in lines:
        try:
            raw = json.loads(line)
            found.add((date.fromisoformat(raw["day"]), str(raw["report"])))
        except (ValueError, KeyError, TypeError):
            # A line cut short by a crash. The report it named is simply asked for once more.
            continue
    return found


def _note_not_there(paths: Paths, pulls: Iterable[PlannedPull], at: datetime) -> None:
    """Write down that the NBA has no such reports, so no later run asks again."""
    lines = [
        json.dumps({"day": key[0].isoformat(), "report": key[1], "at": at.isoformat()}) + "\n"
        for key in map(_key_of, pulls)
    ]
    if not lines:
        return
    file = paths.writable(paths.injury_backfill_log)
    handle = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(handle, "".join(lines).encode("utf-8"))
    finally:
        os.close(handle)


def season_days(schedule: Schedule, first: date | None = None, last: date | None = None) -> list[date]:
    """The days of a season whose reports matter, within a range of dates: from the day before its
    first game to the day of its last."""
    if not schedule.games:
        return []
    start, end = schedule.games[0].day - timedelta(days=1), schedule.games[-1].day
    start = max(start, first) if first is not None else start
    end = min(end, last) if last is not None else end
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


def left_to_live(paths: Paths, day: date, daily: DailySettings, now: datetime) -> bool:
    """Whether a day belongs to the live collectors: it isn't over, or its own plan holds injury pulls."""
    if now < planner.day_start(day + timedelta(days=1), daily):
        return True
    plan = plans.read_plan(paths, day)
    return plan is not None and any(pull.collector == injuries.COLLECTOR for pull in plan.pulls)


def plan_day(paths: Paths, season: str, day: date, rules: TimedSettings, not_there: set[_Key]) -> DayWork:
    """One day's reports, each with where it stands."""
    held = {
        str(companion.params.get("report", ""))
        for companion in saved_on(paths, nba.INJURY_SOURCE, injuries.ENDPOINT, season, day)
    }
    asks = []
    for pull in injuries.past(day, rules, season):
        key = _key_of(pull)
        if key[1] in held:
            where = Where.SAVED
        elif key in not_there:
            where = Where.NOT_THERE
        else:
            where = Where.TO_FETCH
        asks.append(Ask(pull, where))
    return DayWork(season, day, tuple(asks))


def survey(
    paths: Paths,
    schedules: Sequence[Schedule],
    rules: TimedSettings,
    daily: DailySettings,
    now: datetime,
    first: date | None = None,
    last: date | None = None,
) -> tuple[list[DayWork], list[date]]:
    """Every day's reports for the seasons, oldest first. Also the days left to the live collectors."""
    not_there = _read_log(paths)
    found: list[DayWork] = []
    skipped: list[date] = []
    for each in schedules:
        for day in season_days(each, first, last):
            if left_to_live(paths, day, daily, now):
                skipped.append(day)
            else:
                found.append(plan_day(paths, each.season, day, rules, not_there))
    return found, skipped


class _Known:
    """A report the archive holds, to check the host by: the last one the run saved, or else the newest
    one of the seasons, which is looked for the first time it is needed."""

    def __init__(self, paths: Paths, rules: TimedSettings, schedules: Sequence[Schedule]) -> None:
        self._paths, self._rules, self._schedules = paths, rules, schedules
        self._pull: PlannedPull | None = None
        self._looked = False

    def note(self, pull: PlannedPull) -> None:
        self._pull = pull

    def get(self) -> PlannedPull | None:
        if self._pull is None and not self._looked:
            self._looked = True
            self._pull = self._newest()
        return self._pull

    def _newest(self) -> PlannedPull | None:
        for each in reversed(self._schedules):
            for day in reversed(season_days(each)):
                if not saved_on(self._paths, nba.INJURY_SOURCE, injuries.ENDPOINT, each.season, day):
                    continue
                work = plan_day(self._paths, each.season, day, self._rules, set())
                held = [ask.pull for ask in work.asks if ask.where is Where.SAVED]
                if held:
                    return held[-1]
        return None


def _still_served(fetcher: Fetcher, known: PlannedPull) -> bool:
    """Whether the host still serves a report that is already saved. Nothing is written: the answer is
    the same as the saved copy."""
    job = replace(injuries.job_for_pull(known), only_if_changed=True)
    (outcome,) = fetcher.run([job])
    return outcome.done


def _fetch_day(
    paths: Paths, fetcher: Fetcher, clock: Clock, work: DayWork, runs: Counter[str], known: _Known
) -> DayFetched:
    """Fetch one day's reports. Raises _StopError to end the run. ``runs`` counts the failures and the
    turned-down answers in a row, and ``known`` finds a report the archive has, if there is one."""
    fetched = DayFetched(work)
    # One job for each ask, found again by the job the fetcher hands back.
    owner: dict[int, Ask] = {}
    todo = []
    for ask in work.to_fetch:
        job = injuries.job_for_pull(ask.pull)
        owner[id(job)] = ask
        todo.append(job)
    absent: list[PlannedPull] = []

    def ended(outcome: Outcome) -> None:
        ask = owner[id(outcome.job)]
        if outcome.done:
            fetched.results[Where.SAVED] += 1
            runs.clear()
            known.note(ask.pull)
        elif outcome.absent:
            fetched.results[Where.NOT_THERE] += 1
            absent.append(ask.pull)
            runs["failed"] = 0
        elif outcome.result is Result.REJECTED:
            fetched.results["turned down"] += 1
            runs["turned down"] += 1
            if runs["turned down"] >= _MOST_TURNED_DOWN:
                raise _StopError(Ended.TURNED_DOWN, outcome.detail)
        else:
            fetched.results["failed"] += 1
            runs["failed"] += 1
            if runs["failed"] >= _MOST_FAILED:
                raise _StopError(Ended.FAILED, outcome.detail)
            clock.sleep(_AFTER_A_FAILURE_SECONDS)

    try:
        fetcher.run(todo, ended)
    except _StopError as stop:
        stop.fetched = fetched
        raise
    if absent and not fetched.results[Where.SAVED]:
        # Nothing of the day came back. The NBA may have issued none, or the host may be refusing.
        held = known.get()
        if held is None:
            fetched.unchecked = True
            return fetched
        if not _still_served(fetcher, held):
            raise _StopError(
                Ended.REFUSED,
                f"{nba.INJURY_HOST} now says it doesn't have a report it served before, so it is "
                "probably turning this computer away",
            )
    _note_not_there(paths, absent, clock.now())
    return fetched


def run(
    paths: Paths,
    rules: TimedSettings,
    daily: DailySettings,
    fetcher: Fetcher,
    clock: Clock,
    schedules: Sequence[Schedule],
    *,
    first: date | None = None,
    last: date | None = None,
    dry_run: bool = False,
    on_survey: Callable[[Report], None] | None = None,
    on_day: Callable[[DayFetched], None] | None = None,
) -> Report:
    """Fetch the past reports the archive doesn't hold, and return what happened.

    ``schedules`` are the seasons to fetch, in order. With ``dry_run`` nothing is fetched or written.
    ``on_survey`` hears what there is to do before anything is fetched, and ``on_day`` each day as it
    ends.
    """
    found, skipped = survey(paths, schedules, rules, daily, clock.now(), first, last)
    report = Report(survey=found, left_to_live=skipped)
    if on_survey is not None:
        on_survey(report)
    if dry_run:
        return report

    runs: Counter[str] = Counter()
    known = _Known(paths, rules, schedules)
    for work in found:
        if not work.to_fetch:
            continue
        try:
            fetched = _fetch_day(paths, fetcher, clock, work, runs, known)
        except _StopError as stop:
            report.ended, report.ended_at, report.problem = stop.why, work.day, stop.problem
            if stop.fetched is not None:
                report.fetched.append(stop.fetched)
            break
        report.fetched.append(fetched)
        if on_day is not None:
            on_day(fetched)
    return report


def totals(works: Iterable[DayWork]) -> Counter[str]:
    """How many of some days' reports stand where."""
    return Counter(ask.where for work in works for ask in work.asks)
