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
- **Odds first.** The game lines go first, the props behind them, and only then the polls of the NBA's
  pages and the injury reports. A closing snapshot has one minute and a closing prop can't be bought
  back, and a page that gives no answer takes half a minute. When an odds pull comes due while the run
  is still at the others, it is fetched before the next of them.
- **Today only.** What an earlier day still owes, such as injury reports from a night the laptop slept
  through, is caught up by the daily run.
- **Credits are spent only with leave.** Odds pulls are planned and fetched only when the caller hands
  over the odds rules. A prop call needs the game's ID from a saved game-line response. While fewer
  credits remain than the reserve, the snapshots that aren't labeled are held back.
"""

import fcntl
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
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


class _OddsAreDueError(Exception):
    """Raised from between two polls when an odds pull has come due meanwhile."""


def _in_order(pulls: list[PlannedPull]) -> list[PlannedPull]:
    """Game lines first and then props, since a snapshot has the shortest time and a closing one has a
    minute. Then polls, because a poll that is late is lost. A report that is late is only late."""
    return sorted(
        pulls,
        key=lambda pull: (
            pull.source != odds.SOURCE,
            _is_props(pull),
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

    # A dry run only looks, so it never keeps the run that fetches from starting.
    with nullcontext(True) if dry_run else _only_one(paths) as free:
        if not free:
            return TimedReport(today=today, plan=planned(write=False), busy=True)
        plan = planned(write=not dry_run)
        result = TimedReport(today=today, plan=plan, credits=odds.read_credits(paths))
        before = planner.standings(paths, plan, rules, now)

        def credits_short() -> bool:
            """Whether fewer credits remain than the reserve, by The Odds API's last word."""
            last = odds.read_credits(paths)
            return odds_rules is not None and last is not None and last.remaining < odds_rules.reserve_credits

        short = credits_short()
        due: list[PlannedPull] = []
        unpaid: list[PlannedPull] = []
        held: list[PlannedPull] = []
        # The odds pulls that come due later today. One that does while this run is still at the polls
        # and the reports is fetched by this run: the next one may start too late for it.
        coming: list[PlannedPull] = []

        for pull in plan.pulls:
            if not pull.timed:
                continue
            is_odds = pull.source == odds.SOURCE
            if before[pull.key].due(now):
                if is_odds and odds_rules is None:
                    # Never counted as due, so that a run without leave to spend doesn't wake for it.
                    unpaid.append(pull)
                elif is_odds and short and not pull.labeled:
                    held.append(pull)
                else:
                    due.append(pull)
            elif is_odds and odds_rules is not None and pull.due_at > now:
                coming.append(pull)
        result.due, result.unpaid = tuple(_in_order(due)), tuple(unpaid)
        season = schedule.season_of(today, schedules)
        playing = [game for each in schedules for game in each.games if game.day == today]

        owner: dict[int, PlannedPull] = {}
        left: list[PlannedPull] = []
        unlisted: list[PlannedPull] = []
        # Props whose game no saved response lists yet.
        waiting: set[str] = set()

        def ended(outcome: Outcome) -> None:
            pull_id = outcome.job.pull.pull_id
            assert pull_id is not None
            pull = owner[pull_id]
            planner.record(paths, today, pull_id, outcome, clock.now())
            result.charged += odds.charged(outcome.headers) or 0
            result.ended.append((pull, outcome))
            if report is not None:
                report(pull, outcome)

        def ready(pulls: list[PlannedPull]) -> list[PlannedPull]:
            """The pulls whose host can be asked soon. The others are left for a later run."""
            can = []
            for pull in pulls:
                ready_at = fetcher.ready_at(planner.host_of(pull))
                if ready_at is not None and ready_at > clock.now() + timedelta(seconds=MOST_WAIT_SECONDS):
                    left.append(pull)
                else:
                    can.append(pull)
            return can

        def job(pull: PlannedPull, event_id: str | None = None) -> Job:
            owner[pull.pull_id] = pull
            return planner.job_for(paths, pull, event_id)

        def plan_again() -> None:
            """Add what the game lines just saved bring to the plan: a game's closing snapshots, once the
            books list it or move its start. They may come due before the next run."""
            nonlocal plan
            known = {pull.key for pull in plan.pulls}
            plan = result.plan = planned(write=True)
            coming.extend(pull for pull in plan.pulls if pull.key not in known and pull.source == odds.SOURCE)

        def came_due() -> list[PlannedPull]:
            """The odds pulls that came due since this run last looked, taken out of ``coming``.

            One whose time went by as well, during a slow call, was missed: credits spent on it now would
            buy the prices of a game that has started. And the run's own calls may have taken the credits
            below the reserve, which holds back the pulls without a label.
            """
            at = clock.now()
            found = [pull for pull in coming if pull.due_at <= at]
            coming[:] = [pull for pull in coming if pull.due_at > at]
            found = [pull for pull in found if pull.expires_at is None or at < pull.expires_at]
            if credits_short():
                held.extend(pull for pull in found if not pull.labeled)
                found = [pull for pull in found if pull.labeled]
            return _in_order(found)

        def fetch_odds(pulls: list[PlannedPull]) -> None:
            """The game lines, and behind them each game's props. A game-line call that fails is tried
            again after its waits, and the props of the games that are listed already don't wait for it."""
            pulls = ready(pulls)
            props = [pull for pull in pulls if _is_props(pull)]
            listed = odds.listings(paths, season, today, playing) if props else {}
            new = [pull for pull in props if pull.game_id not in listed]
            jobs = [job(pull) for pull in pulls if not _is_props(pull)]
            has_lines = bool(jobs)
            jobs += [job(pull, listed[pull.game_id].event_id) for pull in props if pull.game_id in listed]
            if jobs:
                fetcher.run(jobs, ended)
            if has_lines:
                plan_again()
            if not new:
                return
            if has_lines:
                # The response just saved may be the first to list a game.
                listed = odds.listings(paths, season, today, playing)
            answered_at = odds.last_listed_at(paths, season, today)
            jobs = []
            for pull in new:
                if pull.game_id in listed:
                    jobs.append(job(pull, listed[pull.game_id].event_id))
                elif answered_at is not None and answered_at >= pull.due_at:
                    # The Odds API has answered since the props came due and has no such game, so there is
                    # nothing to ask for.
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
                    # No game-line response is saved since the props came due. One from earlier says
                    # nothing of a game that was posted late, so a later run looks again.
                    waiting.add(pull.key)
            if jobs:
                fetcher.run(jobs, ended)

        def fetch_others(pulls: list[PlannedPull], until: datetime | None) -> list[PlannedPull]:
            """The polls and the reports, up to the moment the next odds pull comes due. Returns those
            that weren't reached by then."""
            jobs = [job(pull) for pull in pulls]
            to_go = {pull.pull_id for pull in pulls}

            def one_more(outcome: Outcome) -> None:
                ended(outcome)
                to_go.discard(outcome.job.pull.pull_id or 0)
                if to_go and until is not None and clock.now() >= until:
                    raise _OddsAreDueError

            try:
                fetcher.run(jobs, one_more)
            except _OddsAreDueError:
                return [pull for pull in pulls if pull.pull_id in to_go]
            return []

        now_odds = [pull for pull in result.due if pull.source == odds.SOURCE]
        others = [pull for pull in result.due if pull.source != odds.SOURCE]
        if dry_run:
            ready(list(result.due))
        else:
            fetch_odds(now_odds)
            others = ready(others)
            while True:
                now_odds = came_due()
                if now_odds:
                    result.due += tuple(now_odds)
                    fetch_odds(now_odds)
                elif others:
                    others = fetch_others(others, min((pull.due_at for pull in coming), default=None))
                else:
                    break
        result.held, result.left, result.unlisted = tuple(held), tuple(left), tuple(unlisted)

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
