"""The daily run: the schedule, last night's games, second pulls, and whatever an earlier day still owes.

Every run does the same four things, whether it is the morning run, a second run the same day or the
first run after a week with the laptop shut:

1. fetch the schedule, which says which games exist and which are finished;
2. find the first day that isn't complete;
3. plan each day from there up to today, in order;
4. fetch whatever is planned, due and not done.

A pull that is done is never fetched again, so running it twice costs one schedule request.

The team rosters are in today's plan, and once a week so are the reference files that change slowly.
They are fetched here with the rest.

The pulls made at a set minute are in the same plans. Today's are left to the timed run. Those of an
earlier day that can still be fetched, which is its injury reports, are caught up here.

A game file that is missing or incomplete is asked for again here, once a day, and listed as a gap when
asking doesn't help. ``watch`` has the rules.

Odds cost credits, so they are planned and fetched only when the caller hands over the odds rules. Then
today's snapshots go into today's plan for the timed run, and each labeled game-line snapshot that
yesterday missed is bought back here from the historical endpoint.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from swish.collectors import planner, plans, watch
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Fetcher, Job, Outcome, Retry
from swish.collectors.planner import Standing, Status
from swish.collectors.plans import DayPlan, PlannedPull
from swish.collectors.sources import odds, schedule
from swish.collectors.watch import Settled
from swish.common import (
    Clock,
    DailySettings,
    GapSettings,
    OddsSettings,
    Paths,
    ReferenceSettings,
    TimedSettings,
)


@dataclass(frozen=True)
class DayWork:
    """One day of a run: its plan, where each pull stood before the run, and the pulls to fetch."""

    plan: DayPlan
    before: dict[str, Standing]
    to_fetch: tuple[PlannedPull, ...]

    @property
    def day(self) -> date:
        return self.plan.day


@dataclass
class RunReport:
    """What a daily run found and did."""

    today: date
    first_day: date
    days: list[DayWork] = field(default_factory=list)
    # How the schedule pull at the start of the run ended. None on a dry run.
    schedule: Outcome | None = None
    outcomes: list[Outcome] = field(default_factory=list)
    # Where each pull stands after the run, by day and then by the pull's key.
    after: dict[date, dict[str, Standing]] = field(default_factory=dict)
    complete: list[date] = field(default_factory=list)
    # The credits the run's odds calls were charged.
    charged: int = 0
    # The game files the run listed as gaps by itself, and the ones it took off that list again.
    settled: Settled = field(default_factory=Settled)
    # Why the watch on game files couldn't do part of its work, if it couldn't. The rest of the run
    # goes ahead without it.
    gap_problems: list[str] = field(default_factory=list)

    def statuses(self, day: date) -> Counter[Status]:
        return Counter(standing.status for standing in self.after[day].values())


def _work(
    paths: Paths,
    plan: DayPlan,
    rules: DailySettings,
    now: datetime,
    taken: set[tuple[str, str, str]],
    already_tried: set[int],
    today: date,
    spend: bool,
) -> DayWork:
    """A day's work. ``taken`` holds the game files an earlier day of this run is already fetching.

    After a gap, a game's first pull and its second pull can both be due. One fetch then serves both,
    because a file fetched now is as corrected as the second pull would be.
    """
    before = planner.standings(paths, plan, rules, now)
    to_fetch: list[PlannedPull] = []
    for pull in plan.pulls:
        if not before[pull.key].due(now) or pull.pull_id in already_tried:
            continue
        if pull.timed and plan.day == today:
            # The timed run fetches today's at their minute.
            continue
        if pull.source == odds.SOURCE and not spend:
            continue
        if pull.game_id is not None:
            file = (pull.source, pull.endpoint, pull.game_id)
            if file in taken and (pull.not_before is None or pull.not_before <= now):
                continue
            taken.add(file)
        to_fetch.append(pull)
    return DayWork(plan, before, tuple(to_fetch))


def run(
    paths: Paths,
    rules: DailySettings,
    fetcher: Fetcher,
    clock: Clock,
    *,
    start: date | None = None,
    dry_run: bool = False,
    report: Callable[[date, PlannedPull, Outcome], None] | None = None,
    on_retry: Callable[[Retry], None] | None = None,
    on_plan: Callable[[RunReport], None] | None = None,
    timed: TimedSettings | None = None,
    odds_rules: OddsSettings | None = None,
    reference_rules: ReferenceSettings | None = None,
    gap_rules: GapSettings | None = None,
) -> RunReport:
    """Carry out a daily run and return what it did.

    ``start`` plans from that day instead of the first day that isn't complete. With ``dry_run`` nothing
    is fetched and nothing is written: the report says what a run would do. ``on_plan`` hears the plan
    before anything in it is fetched, and ``report`` hears of each pull as it ends. ``timed`` gives the
    rules for the pulls made at a set minute. Without it none are planned. ``odds_rules`` is the leave
    to spend credits. Without it no odds pull is planned, and none already in a plan is fetched.
    ``reference_rules`` gives the rules for the team rosters and the weekly reference files. Without
    it none are planned. ``gap_rules`` gives the rules for the game files that are missing or
    incomplete. Without it none is asked for again, and none is listed as a gap.
    """
    now = clock.now()
    today = planner.collecting_day(now, rules)
    if start is not None and start > today:
        raise CollectorError(f"{start} hasn't started yet. The collecting day is {today}.")

    result = RunReport(today=today, first_day=today)

    def record(day: date, pull: PlannedPull, outcome: Outcome) -> None:
        planner.record(paths, day, pull.pull_id, outcome, clock.now())
        result.charged += odds.charged(outcome.headers) or 0

    already_tried: set[int] = set()
    if not dry_run:
        # Schedule first. Today's plan needs a schedule pull to record this against.
        # The reference files are left to the plan made below, once the schedule is in, so that they
        # come after last night's games and are fetched after them.
        opening = planner.plan_day(paths, today, schedule.load_all(paths), rules, now, timed=timed)
        pull = next(each for each in opening.pulls if each.collector == schedule.COLLECTOR)
        (result.schedule,) = fetcher.run([planner.job_for(paths, pull)], on_retry=on_retry)
        record(today, pull, result.schedule)
        already_tried.add(pull.pull_id)

    schedules = schedule.load_all(paths)
    if not schedules:
        raise CollectorError(
            "No schedule is saved and none could be fetched, so swish doesn't know which games exist."
            if not dry_run
            else "No schedule is saved yet. Run `swish collect schedule` first."
        )
    now = clock.now()
    result.first_day = start if start is not None else planner.first_open_day(paths, today, rules, now)
    if start is None and not dry_run:
        # Every day before the first open one was just found complete. Say so in its plan file, so that
        # the day is still known to be complete once it is too old to be checked against the archive.
        for earlier in plans.days(paths):
            if 0 < (today - earlier).days <= rules.recheck_days and earlier < result.first_day:
                found = plans.read_plan(paths, earlier)
                if found is not None:
                    plans.mark_complete(paths, found)
    day = result.first_day
    if start is None and odds_rules is not None:
        # A day that is finished with in every other way may still have a missed snapshot to buy back,
        # so the last days are planned again whether or not they are complete.
        recent = [each for each in plans.days(paths) if 0 < (today - each).days <= odds_rules.buy_back_days]
        day = min([day, *recent])
    taken: set[tuple[str, str, str]] = set()
    while day <= today:
        plan = planner.plan_day(
            paths,
            day,
            schedules,
            rules,
            now,
            write=not dry_run,
            timed=timed,
            odds_rules=odds_rules,
            reference_rules=reference_rules,
            gap_rules=gap_rules,
            gap_problem=result.gap_problems.append,
        )
        result.days.append(
            _work(paths, plan, rules, now, taken, already_tried, today, odds_rules is not None)
        )
        day += timedelta(days=1)
    if on_plan is not None:
        on_plan(result)

    if not dry_run:
        owner: dict[int, tuple[date, PlannedPull]] = {}
        jobs: list[Job] = []
        for work in result.days:
            for pull in work.to_fetch:
                owner[pull.pull_id] = (work.day, pull)
                jobs.append(planner.job_for(paths, pull))

        def ended(outcome: Outcome) -> None:
            pull_id = outcome.job.pull.pull_id
            assert pull_id is not None
            day, pull = owner[pull_id]
            record(day, pull, outcome)
            if report is not None:
                report(day, pull, outcome)

        result.outcomes = fetcher.run(jobs, ended, on_retry=on_retry)
        if gap_rules is not None:
            try:
                result.settled = watch.settle(paths, schedules, today, gap_rules, clock.now())
            except Exception as error:
                # The files are fetched and saved. The list of known gaps waits for the next run.
                result.gap_problems.append(f"{type(error).__name__}: {error}")

    now = clock.now()
    for work in result.days:
        # A timed run may have added odds pulls to the day while this one was fetching.
        newest = None if dry_run else plans.read_plan(paths, work.day)
        plan = newest or work.plan
        result.after[work.day] = planner.standings(paths, plan, rules, now)
        if plan.settled and all(each.status.final for each in result.after[work.day].values()):
            result.complete.append(work.day)
            if not dry_run:
                plans.mark_complete(paths, plan)
    return result
