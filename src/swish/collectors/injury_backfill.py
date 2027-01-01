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
  is also how such a host turns a computer away, for a day or for a few minutes. So a report isn't
  believed to be missing on one 403. After four in a row, and again at the end of any day that had one,
  a report of another day that was saved before is asked for once more, one that wasn't just fetched. If
  the host says it doesn't have that either, it is refusing this computer: the run ends, and nothing
  of that day is written to the log. On a day that had some reports, the ones that weren't there are
  each asked for a second time too, which finds the ones refused in between.
- **Looking again.** With ``recheck``, the reports the log says aren't there are asked for like the
  rest. It is for a log written while the host was refusing, and for reports the NBA has put up since.
- **Failures.** A request that gets no usable answer is left for the next run, and the next request
  waits a few seconds. The run ends after five of them in a row, and after three answers in a row that
  aren't reports.

Nothing here prints. ``swish collect backfill injuries`` does that.
"""

import json
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import StrEnum

from swish.archive import saved_on, seasons
from swish.collectors import planner, plans
from swish.collectors.alone import one_at_a_time
from swish.collectors.fetcher import Fetcher, Outcome, Result
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import injuries, nba, schedule
from swish.collectors.sources.schedule import Schedule
from swish.common import EASTERN, Clock, DailySettings, Paths, TimedSettings, add_lines, json_line

# The run ends after this many requests in a row that got no usable answer,
_MOST_FAILED = 5
# and after this many answers in a row that aren't reports.
_MOST_TURNED_DOWN = 3
# After this many reports in a row that aren't there, the host is checked before the next one.
_MOST_ABSENT = 4
# The host is checked with a report of one of this many days, each in its turn. It says no to this many of
# them in a row before it is taken to be refusing, in case the NBA has removed a report.
_DAYS_TO_CHECK_BY = 20
_CHECKS = 2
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
    # Some of the day came back as not there and no saved report was at hand to check the host with,
    # so nothing was written to the log and a later run asks again.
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


class _CheckHostError(Exception):
    """Raised from inside a day's requests to check the host before the next one."""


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
        lines = paths.injury_backfill_log.read_text(encoding="utf-8", errors="replace").split("\n")
    except FileNotFoundError:
        return found
    for line in lines:
        raw = json_line(line) or {}
        try:
            found.add((date.fromisoformat(raw["day"]), str(raw["report"])))
        except (ValueError, KeyError, TypeError):
            # A line cut short by a crash. The report it named is simply asked for once more.
            continue
    return found


def _note_not_there(paths: Paths, pulls: Iterable[PlannedPull], at: datetime) -> None:
    """Write down that the NBA has no such reports, so no later run asks again."""
    held = _read_log(paths)
    lines = [
        json.dumps({"day": key[0].isoformat(), "report": key[1], "at": at.isoformat()}) + "\n"
        for key in map(_key_of, pulls)
        if key not in held
    ]
    if lines:
        add_lines(paths.writable(paths.injury_backfill_log), "".join(lines))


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
    """Whether a day is still the live collectors': it isn't over, or the daily run has yet to finish with
    a report in its plan. Once it has, a report they never got is the backfill's to ask for, as after a
    day on which the host turned this computer away."""
    if now < planner.day_start(day + timedelta(days=1), daily):
        return True
    plan = plans.read_plan(paths, day)
    if plan is None:
        return False
    reports = tuple(pull for pull in plan.pulls if pull.collector == injuries.COLLECTOR)
    standings = planner.standings(paths, plan.model_copy(update={"pulls": reports}), daily, now)
    return not all(standing.status.final for standing in standings.values())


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
    recheck: bool = False,
) -> tuple[list[DayWork], list[date]]:
    """Every day's reports for the seasons, oldest first. Also the days left to the live collectors. With
    ``recheck``, a report the log says isn't there is one to fetch."""
    not_there = set() if recheck else _read_log(paths)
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
    """Reports the archive holds, to check the host by. Each is of another day than the one being fetched,
    and they take turns: the answer for a report that was only just asked for can come from a cache that
    still serves it while the host turns everything else away."""

    def __init__(self, paths: Paths, rules: TimedSettings, today: date) -> None:
        self._paths, self._rules = paths, rules
        self._newest = today - timedelta(days=2)
        self._ready: deque[PlannedPull] = deque()
        self._looked = False

    def note(self, pull: PlannedPull) -> None:
        """Add a report the run saved, if there are few to check by and its day has none yet."""
        if len(self._ready) < _DAYS_TO_CHECK_BY and all(
            pull.game_date != each.game_date for each in self._ready
        ):
            self._ready.append(pull)

    def of_another_day(self, day: date) -> PlannedPull | None:
        """The next report to check by that isn't of ``day``, or None if there is none."""
        if not self._looked:
            self._looked = True
            # What the archive held before the run comes before what the run has just saved.
            noted, self._ready = self._ready, deque(self._saved())
            for pull in noted:
                self.note(pull)
        for _ in range(len(self._ready)):
            self._ready.rotate(-1)
            if self._ready[-1].game_date != day:
                return self._ready[-1]
        return None

    def _saved(self) -> Iterator[PlannedPull]:
        """One saved report of each of the newest days that have any, in whichever season. Today's and
        yesterday's are left out: the live collectors have only just fetched them."""
        found = 0
        for season in reversed(seasons(self._paths, nba.INJURY_SOURCE, injuries.ENDPOINT)):
            loaded = schedule.load(self._paths, season)
            for day in reversed(season_days(loaded, last=self._newest)) if loaded is not None else ():
                if not saved_on(self._paths, nba.INJURY_SOURCE, injuries.ENDPOINT, season, day):
                    continue
                work = plan_day(self._paths, season, day, self._rules, set())
                held = [ask.pull for ask in work.asks if ask.where is Where.SAVED]
                if held:
                    yield held[-1]
                    found += 1
                if found >= _DAYS_TO_CHECK_BY:
                    return


def _still_served(fetcher: Fetcher, known: _Known, day: date) -> bool | None:
    """Whether the host still serves reports that are already saved, or None when none is at hand.
    Nothing is written: the answer is the same as the saved copy."""
    asked: set[_Key] = set()
    for _ in range(_CHECKS):
        pull = known.of_another_day(day)
        if pull is None or _key_of(pull) in asked:
            break
        asked.add(_key_of(pull))
        (outcome,) = fetcher.run([replace(injuries.job_for_pull(pull), only_if_changed=True)])
        if outcome.done:
            return True
    return False if asked else None


def _fetch_day(
    paths: Paths, fetcher: Fetcher, clock: Clock, work: DayWork, runs: Counter[str], known: _Known
) -> DayFetched:
    """Fetch one day's reports. Raises _StopError to end the run. ``runs`` counts the failures and the
    turned-down answers in a row, and ``known`` finds reports the archive has, if there are any."""
    fetched = DayFetched(work)
    absent: list[PlannedPull] = []

    def stop(why: Ended, problem: str) -> _StopError:
        stopping = _StopError(why, problem)
        stopping.fetched = fetched
        return stopping

    def served() -> bool:
        """Check the host. Ends the run when it is refusing. False when there is nothing to check by."""
        answer = _still_served(fetcher, known, work.day)
        if answer is False:
            raise stop(
                Ended.REFUSED,
                f"{nba.INJURY_HOST} now says it doesn't have a report it served before, so it is "
                "probably turning this computer away",
            )
        return answer is True

    def ask_for(pulls: Sequence[PlannedPull]) -> None:
        """Ask for some of the day's reports, and check the host after several in a row aren't there."""
        # One job for each report, found again by the job the fetcher hands back.
        left = {id(job): (job, pull) for pull in pulls for job in (injuries.job_for_pull(pull),)}
        in_a_row = 0

        def ended(outcome: Outcome) -> None:
            nonlocal in_a_row
            _, pull = left.pop(id(outcome.job))
            in_a_row = in_a_row + 1 if outcome.absent else 0
            if outcome.done:
                fetched.results[Where.SAVED] += 1
                runs.clear()
                known.note(pull)
            elif outcome.absent:
                fetched.results[Where.NOT_THERE] += 1
                absent.append(pull)
                runs["failed"] = 0
                if in_a_row == _MOST_ABSENT and left:
                    raise _CheckHostError
            elif outcome.result is Result.REJECTED:
                fetched.results["turned down"] += 1
                runs["turned down"] += 1
                if runs["turned down"] >= _MOST_TURNED_DOWN:
                    raise stop(Ended.TURNED_DOWN, outcome.detail)
            else:
                fetched.results["failed"] += 1
                runs["failed"] += 1
                if runs["failed"] >= _MOST_FAILED:
                    raise stop(Ended.FAILED, outcome.detail)
                clock.sleep(_AFTER_A_FAILURE_SECONDS)

        while left:
            try:
                fetcher.run([job for job, _ in left.values()], ended)
            except _CheckHostError:
                served()
                # The next check comes after as many again, so a host that begins to refuse later in a
                # day that lacks some reports is found out as soon.
                in_a_row = 0

    ask_for([ask.pull for ask in work.to_fetch])
    if absent and fetched.results[Where.SAVED]:
        # The host refused for a while, or the NBA issued all but these. The second answer tells.
        again = list(absent)
        absent.clear()
        fetched.results[Where.NOT_THERE] = 0
        ask_for(again)
    if absent:
        if not served():
            fetched.unchecked = True
            return fetched
        _note_not_there(paths, absent, clock.now())
    return fetched


@one_at_a_time("injury")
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
    recheck: bool = False,
    on_survey: Callable[[Report], None] | None = None,
    on_day: Callable[[DayFetched], None] | None = None,
) -> Report:
    """Fetch the past reports the archive doesn't hold, and return what happened.

    ``schedules`` are the seasons to fetch, in order. With ``dry_run`` nothing is fetched or written.
    With ``recheck``, the reports the log says aren't there are asked for again.
    ``on_survey`` hears what there is to do before anything is fetched, and ``on_day`` each day as it
    ends.
    """
    found, skipped = survey(paths, schedules, rules, daily, clock.now(), first, last, recheck)
    report = Report(survey=found, left_to_live=skipped)
    if on_survey is not None:
        on_survey(report)
    if dry_run:
        return report

    runs: Counter[str] = Counter()
    known = _Known(paths, rules, clock.now().astimezone(EASTERN).date())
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
