"""The timed run: the pulls that happen at a set minute.

Injury reports, the lineups file, the referee page, the afternoon transaction log and the odds snapshots
are in the day's plan beside the morning's pulls, each with the minute it is due. A timed run fetches
whichever of today's are due now and ends. It is started every minute, by cron or by ``watch``, and each
start works out afresh what is due, so a minute that was skipped costs only the polls that belonged to
it.

- **It never waits.** It reads the day's plan file and never the database. A pull whose host can't be
  asked yet without a long wait is left for a later run, and a failed request to the NBA is not tried
  again within the run. An odds call that fails is tried again within the minute, because a snapshot
  has no later.
- **One at a time.** A timed run that starts while another is still working ends at once.
- **Today only.** What an earlier day still owes, such as injury reports from a night the laptop slept
  through, is caught up by the daily run.
- **Credits are spent only with leave.** Odds pulls are planned and fetched only when the caller hands
  over the odds rules. The game-line call goes first and each game's prop call after it, because a
  prop call needs the game's ID from a saved game-line response. While fewer credits remain than the
  reserve, the snapshots that aren't labeled are held back.
"""

import fcntl
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from swish.collectors import planner, plans
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Fetcher, Job, Outcome, Result
from swish.collectors.planner import Standing, Status
from swish.collectors.plans import Attempt, DayPlan, PlannedPull
from swish.collectors.sources import odds, schedule
from swish.common import Clock, DailySettings, OddsSettings, Paths, TimedSettings

# A pull waits this long at most for its host's turn. With a longer wait ahead it is left for a later
# run, so that the referee page's ten-minute gap never holds up a poll of the lineups file.
MOST_WAIT_SECONDS = 10.0
# How soon a pull whose request failed is tried again, while it is still due.
LOOK_AGAIN_SECONDS = 30.0
# The longest a watch sleeps, so that pulls added to the plan meanwhile are not found late.
LONGEST_SLEEP_SECONDS = 900.0


@dataclass
class TimedReport:
    """What one timed run found and did."""

    today: date
    plan: DayPlan
    # Another timed run was still working, so this one did nothing.
    busy: bool = False
    # The pulls that were due, and those of them left for a later run because their host wasn't ready.
    due: tuple[PlannedPull, ...] = ()
    left: tuple[PlannedPull, ...] = ()
    ended: list[tuple[PlannedPull, Outcome]] = field(default_factory=list)
    # Odds pulls that were due and not fetched: ``unpaid`` because this run has no leave to spend
    # credits, ``held`` because fewer credits remain than the reserve, and ``unlisted`` prop pulls
    # because The Odds API's game lines don't list their game.
    unpaid: tuple[PlannedPull, ...] = ()
    held: tuple[PlannedPull, ...] = ()
    unlisted: tuple[PlannedPull, ...] = ()
    # The credits this run was charged, and The Odds API's last word on what remains.
    charged: int = 0
    credits: odds.Credits | None = None
    # Where each of today's timed pulls stands after the run, by the pull's key.
    after: dict[str, Standing] = field(default_factory=dict)
    # When a run next has something to do. None when today has no timed pull left.
    next_at: datetime | None = None

    @property
    def timed(self) -> list[PlannedPull]:
        return [pull for pull in self.plan.pulls if pull.timed]

    @property
    def polls_end_at(self) -> datetime | None:
        """When the last poll of the lineups file or the referee page runs out. None on a day without
        games."""
        return max((pull.expires_at for pull in self.timed if pull.expires_at is not None), default=None)

    def statuses(self) -> Counter[Status]:
        return Counter(standing.status for standing in self.after.values())


@contextmanager
def _only_one(paths: Paths) -> Iterator[bool]:
    """Hold the timed run's lock. Gives False, without waiting, when another run holds it."""
    file = paths.writable(paths.timed_run_lock_file)
    if not file.parent.is_dir():
        raise CollectorError(f"The folder {file.parent} doesn't exist. Run `swish doctor` to create it.")
    with file.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _in_order(pulls: list[PlannedPull]) -> list[PlannedPull]:
    """Game lines first, since a snapshot has the shortest time. Then polls, because a poll that is late
    is lost. A report that is late is only late."""
    return sorted(
        pulls,
        key=lambda pull: (
            (pull.source, pull.endpoint) != (odds.SOURCE, odds.GAME_LINES),
            pull.expires_at is None,
            pull.due_at,
            pull.pull_id,
        ),
    )


def _is_props(pull: PlannedPull) -> bool:
    return (pull.source, pull.endpoint) == (odds.SOURCE, odds.PROPS)


def _next_run_at(
    result: TimedReport, fetcher: Fetcher, now: datetime, not_fetched: set[str], waiting: set[str]
) -> datetime | None:
    """When a run next has something to do: the earliest time one of today's timed pulls can be tried.

    For most pulls that is the time they come due. A pull that is due already is waiting for something
    else: for its host, if the host can't be asked yet, or for a short pause after a try that failed.
    ``not_fetched`` holds the pulls no run will fetch as things stand, and ``waiting`` those that wait
    for another pull to succeed first.
    """
    tried = {pull.key for pull, _ in result.ended} | waiting
    ready: dict[str, datetime | None] = {}
    times: list[datetime] = []
    for pull in result.timed:
        standing = result.after[pull.key]
        if standing.status.final or standing.next_try_at is None or pull.key in not_fetched:
            continue
        at = standing.next_try_at
        if at <= now:
            host = planner.host_of(pull)
            if host not in ready:
                ready[host] = fetcher.ready_at(host)
            free_at = ready[host]
            if free_at is not None and free_at > now + timedelta(seconds=MOST_WAIT_SECONDS):
                at = free_at
            elif pull.key in tried:
                at = now + timedelta(seconds=LOOK_AGAIN_SECONDS)
        times.append(at)
    return min(times, default=None)


def run(
    paths: Paths,
    rules: DailySettings,
    timed: TimedSettings,
    fetcher: Fetcher,
    clock: Clock,
    *,
    odds_rules: OddsSettings | None = None,
    dry_run: bool = False,
    report: Callable[[PlannedPull, Outcome], None] | None = None,
) -> TimedReport:
    """Fetch today's timed pulls that are due now, and return what happened.

    ``odds_rules`` is the leave to spend credits: without it no odds pull is planned or fetched. With
    ``dry_run`` nothing is fetched and nothing is written. ``report`` hears of each pull as it ends.
    """
    now = clock.now()
    today = planner.collecting_day(now, rules)
    schedules = schedule.load_all(paths)

    def planned(write: bool) -> DayPlan:
        # Planned afresh by every run: the odds snapshots around a game's start are known only once a
        # game-line response has listed the game. A plan that already holds everything is not rewritten.
        return planner.plan_day(
            paths, today, schedules, rules, now, write=write, timed=timed, odds_rules=odds_rules
        )

    with _only_one(paths) as free:
        if not free:
            return TimedReport(today=today, plan=planned(write=False), busy=True)
        plan = planned(write=not dry_run)
        result = TimedReport(today=today, plan=plan, credits=odds.read_credits(paths))
        before = planner.standings(paths, plan, rules, now)

        short = (
            odds_rules is not None
            and result.credits is not None
            and result.credits.remaining < odds_rules.reserve_credits
        )
        due: list[PlannedPull] = []
        unpaid: list[PlannedPull] = []
        held: list[PlannedPull] = []
        for pull in plan.pulls:
            if not pull.timed:
                continue
            if pull.source == odds.SOURCE and odds_rules is None:
                # Never counted as due, so that a run without leave to spend doesn't wake for it.
                if before[pull.key].due(now):
                    unpaid.append(pull)
            elif before[pull.key].due(now):
                (held if pull.source == odds.SOURCE and short and not pull.labeled else due).append(pull)
        due = _in_order(due)
        result.due, result.unpaid, result.held = tuple(due), tuple(unpaid), tuple(held)

        owner: dict[int, PlannedPull] = {}

        def ended(outcome: Outcome) -> None:
            pull_id = outcome.job.pull.pull_id
            assert pull_id is not None
            pull = owner[pull_id]
            planner.record(paths, today, pull_id, outcome, clock.now())
            result.charged += odds.charged(outcome.headers) or 0
            result.ended.append((pull, outcome))
            if report is not None:
                report(pull, outcome)

        jobs: list[Job] = []
        left: list[PlannedPull] = []
        for pull in due:
            if _is_props(pull):
                continue
            job = planner.job_for(paths, pull)
            ready_at = fetcher.ready_at(job.request.host)
            if ready_at is not None and ready_at > now + timedelta(seconds=MOST_WAIT_SECONDS):
                left.append(pull)
                continue
            jobs.append(job)
            owner[pull.pull_id] = pull
        result.left = tuple(left)
        if jobs and not dry_run:
            fetcher.run(jobs, ended)

        # Props go after the game lines: the response just saved may be the first to list a game.
        props = [pull for pull in due if _is_props(pull)]
        waiting: set[str] = set()
        if props and not dry_run:
            season = schedule.season_of(today, schedules)
            playing = [game for each in schedules for game in each.games if game.day == today]
            listed = odds.listings(paths, season, today, playing)
            answered = odds.last_listed_at(paths, season, today) is not None
            jobs, unlisted = [], []
            for pull in props:
                game = listed.get(pull.game_id or "")
                if game is not None:
                    jobs.append(planner.job_for(paths, pull, game.event_id))
                    owner[pull.pull_id] = pull
                elif answered:
                    # The Odds API answered today and has no such game, so there is nothing to ask for.
                    unlisted.append(pull)
                    absent = Attempt(
                        pull_id=pull.pull_id,
                        at=clock.now(),
                        result=Result.FAILED.value,
                        detail="The Odds API's game lines don't list this game",
                        absent=True,
                    )
                    plans.record_attempt(paths, today, absent)
                else:
                    # No game-line response is saved yet today. A later run looks again.
                    waiting.add(pull.key)
            result.unlisted = tuple(unlisted)
            if jobs:
                fetcher.run(jobs, ended)

        now = clock.now()
        standings = planner.standings(paths, plan, rules, now)
        result.after = {pull.key: standings[pull.key] for pull in result.timed}
        result.credits = odds.read_credits(paths)
        not_fetched = {pull.key for pull in (*unpaid, *held)}
        if odds_rules is None:
            not_fetched |= {pull.key for pull in result.timed if pull.source == odds.SOURCE}
        result.next_at = _next_run_at(result, fetcher, now, not_fetched, waiting)
        return result


def watch(
    paths: Paths,
    rules: DailySettings,
    timed: TimedSettings,
    fetcher: Fetcher,
    clock: Clock,
    *,
    odds_rules: OddsSettings | None = None,
    report: Callable[[PlannedPull, Outcome], None] | None = None,
    on_start: Callable[[TimedReport, datetime], None] | None = None,
    on_run: Callable[[TimedReport], None] | None = None,
) -> list[TimedReport]:
    """Do a timed run whenever a pull comes due, until the day's last poll has run out.

    On a day without games only injury reports are due, and the watch runs until the collecting day
    ends. ``on_start`` hears the first run and the time the watch will end, and ``on_run`` each run.
    """
    runs: list[TimedReport] = []
    day: date | None = None
    while True:
        result = run(paths, rules, timed, fetcher, clock, odds_rules=odds_rules, report=report)
        day = day or result.today
        if result.today != day:
            break
        runs.append(result)
        until = result.polls_end_at or planner.day_start(day + timedelta(days=1), rules)
        if len(runs) == 1 and on_start is not None:
            on_start(result, until)
        if on_run is not None:
            on_run(result)
        now = clock.now()
        if now >= until:
            break
        # While another run holds the lock, this one looks again shortly.
        look_again = now + timedelta(seconds=LOOK_AGAIN_SECONDS)
        wake = look_again if result.busy else (result.next_at or until)
        wake = min(wake, until, now + timedelta(seconds=LONGEST_SLEEP_SECONDS))
        clock.sleep(max((wake - now).total_seconds(), 1.0))
    return runs
