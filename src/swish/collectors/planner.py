"""The planner: which pulls should exist for a day, and where each one stands.

A collecting day starts at the time set in config/collectors.toml, 6:00 AM Eastern, and runs for 24
hours. Its plan lists the pulls due from then on:

- the schedule;
- the eight files of each game played the day before, and the live box score of a game whose summary
  box score the NBA answered with nothing usable;
- a second pull of the files of each game played two days before, once the NBA has corrected them;
- the 30 team rosters, and once a week the reference files that change slowly;
- the pulls made at a set minute: every injury report, and on a game day the polls of the lineups file
  and of the referee page, and the odds and prop snapshots. The timed run fetches those;
- for a game day that is over, a pull that buys back each labeled odds snapshot it missed;
- a pull that asks again for each game file that is missing or incomplete, and now and then for one
  listed as unavailable. ``watch`` says which.

The daily run, catch-up after a gap and a run that was stopped are the same thing: plan each day from
the first one that isn't complete up to today, and fetch whatever is planned and not done.

Where a pull stands is worked out from files, never from memory:

- **done**: the archive holds a good copy for it. If that file is deleted, the pull is no longer done.
- **unchanged**: it was fetched and found the same as the last saved copy.
- **failed**: it was tried without success, and is tried again.
- **unavailable**: the source has nothing for it. Its response still failed its check a day after it
  first did, or the source still said it has no such file at the last time set for asking, or its time
  passed with the source answering and never having it.
- **missed**: its time passed without the source being reached.
- **pending**: none of those yet.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from swish.archive import saved_copy
from swish.collectors import plans, watch
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Job, Outcome, Result
from swish.collectors.plans import Attempt, DayPlan, PlannedPull
from swish.collectors.sources import (
    games,
    injuries,
    lineups,
    nba,
    odds,
    referees,
    reference,
    schedule,
    transactions,
)
from swish.collectors.sources.schedule import Schedule
from swish.common import (
    EASTERN,
    DailySettings,
    GapSettings,
    OddsSettings,
    Paths,
    ReferenceSettings,
    TimedSettings,
)


class Status(StrEnum):
    PENDING = "pending"
    DONE = "done"
    UNCHANGED = "unchanged"
    FAILED = "failed"
    MISSED = "missed"
    UNAVAILABLE = "unavailable"

    @property
    def final(self) -> bool:
        """Whether the pull is finished with, so that no run will try it again."""
        return self not in (Status.PENDING, Status.FAILED)


@dataclass(frozen=True)
class Standing:
    """Where one pull stands."""

    status: Status
    attempts: int = 0
    last_error: str | None = None
    finished_at: datetime | None = None
    # For a pull that isn't finished: the earliest time to try it.
    next_try_at: datetime | None = None
    # What its tries were charged, for a source that charges. None when no try said.
    credits: int | None = None
    # The source answered with a file that failed its check, and will be asked for a whole one again.
    turned_down: bool = False

    def due(self, now: datetime) -> bool:
        """Whether a run at ``now`` should try the pull."""
        return not self.status.final and self.next_try_at is not None and self.next_try_at <= now


def day_start(day: date, rules: DailySettings) -> datetime:
    """When a collecting day starts."""
    return datetime.combine(day, time.fromisoformat(rules.starts_at), EASTERN)


def collecting_day(now: datetime, rules: DailySettings) -> date:
    """The collecting day that ``now`` falls in. Before the start time it is still the day before."""
    starts = time.fromisoformat(rules.starts_at)
    return (now.astimezone(EASTERN) - timedelta(hours=starts.hour, minutes=starts.minute)).date()


def wanted(
    day: date, schedules: Sequence[Schedule], rules: DailySettings, timed: TimedSettings | None = None
) -> tuple[list[PlannedPull], bool]:
    """The pulls a day's plan should hold, and whether that list is settled.

    The list is settled when the schedule it was made from was fetched on or after the day's start and
    no game it covers is still being played. Until then a later run may find more. The pulls made at a
    set minute are planned only when ``timed`` gives their rules.
    """
    start, end = day_start(day, rules), day_start(day + timedelta(days=1), rules)
    pulls = [schedule.planned(start, end)]
    first, second = day - timedelta(days=1), day - timedelta(days=rules.repull_after_days)
    waiting = False
    for each in schedules:
        for game in each.games:
            if game.day not in (first, second):
                continue
            if game.finished:
                pulls.extend(games.planned(game, start, repull=game.day == second))
            elif game.in_progress:
                waiting = True
    if timed is not None:
        pulls.extend(injuries.planned(start, end, timed, schedules))
        today = [game for each in schedules for game in each.games if game.day == day]
        season = schedule.season_of(day, schedules)
        # The schedule gives a game its tip time. A game with none yet is polled for once it has one.
        pulls.extend(referees.planned(day, today, timed, season))
        pulls.extend(lineups.planned(day, today, timed, season))
    fetched = [each.fetched_at for each in schedules if each.fetched_at is not None]
    fresh = bool(fetched) and max(fetched) >= start
    return pulls, fresh and not waiting


def odds_pulls(
    paths: Paths,
    day: date,
    schedules: Sequence[Schedule],
    rules: OddsSettings,
    assume_from: datetime | None = None,
) -> list[PlannedPull]:
    """The odds and prop snapshots of a day, planned around what the saved game lines say of each game.

    Empty on a day without games. ``assume_from`` is for a day that is over or is only being priced:
    see ``odds.planned``.
    """
    playing = [game for each in schedules for game in each.games if game.day == day]
    if not any(game.tip_at is not None for game in playing):
        return []
    books = odds.catalog(paths)
    odds.check_groups(rules, books)
    season = schedule.season_of(day, schedules)
    listed = odds.listings(paths, season, day, playing)
    return odds.planned(day, playing, rules, books, season, listed, assume_from)


def buy_backs(paths: Paths, plan: DayPlan, rules: DailySettings, now: datetime) -> list[PlannedPull]:
    """A pull for each labeled game-line snapshot of a day that was missed, to buy it back the next
    morning.

    Prop snapshots are not bought back. Nor is a snapshot The Odds API answered, and charged for, with
    something that failed its check: that answer is kept under _rejected, and a second one would be
    charged again.
    """
    due_at = day_start(plan.day + timedelta(days=1), rules)
    where = standings(paths, plan, rules, now)
    return [
        odds.buy_back(pull, due_at)
        for pull in plan.pulls
        if pull.source == odds.SOURCE
        and pull.endpoint == odds.GAME_LINES
        and pull.labeled
        and where[pull.key].status is Status.MISSED
    ]


def plan_day(
    paths: Paths,
    day: date,
    schedules: Sequence[Schedule],
    rules: DailySettings,
    now: datetime,
    write: bool = True,
    timed: TimedSettings | None = None,
    odds_rules: OddsSettings | None = None,
    reference_rules: ReferenceSettings | None = None,
    gap_rules: GapSettings | None = None,
    gap_problem: Callable[[str], None] | None = None,
) -> DayPlan:
    """Plan one day: add what it should hold to its plan file, and return the plan.

    With ``write`` off nothing is written, and the pulls that would be new have no ID. The team rosters
    and the weekly reference files are planned only when ``reference_rules`` is given, and the rosters
    only for a day that isn't over. The pulls that ask again for a game file that is missing or
    incomplete are planned only when ``gap_rules`` is given, and only for a day that isn't over. If
    working those out fails, ``gap_problem`` is told why and the day is planned without them. Odds
    pulls are planned only when ``odds_rules`` is given, which is the caller's leave to spend credits:

    - a day that is still going gets its snapshots;
    - a day that is over, and whose plan already holds odds pulls, gets the ones it should have had
      and, while it is recent enough, a pull that buys back each labeled one it missed. A day that had
      no odds pulls gets none afterwards, so a day nobody meant to pay for is never bought.
    """
    pulls, settled = wanted(day, schedules, rules, timed)
    # A game file the NBA answered with nothing usable gets its stand-in, on the first run after.
    pulls.extend(games.stand_ins(paths, pulls))
    existing = plans.read_plan(paths, day)
    start, end = day_start(day, rules), day_start(day + timedelta(days=1), rules)
    over = now >= end
    if reference_rules is not None:
        pulls.extend(reference.planned(day, start, end, reference_rules, schedules, rosters=not over))
        if not over:
            season = schedule.season_of(day, schedules)
            # The afternoon pull is made at a set minute, so it is planned only with the timed rules.
            game_day = any(
                game.day == day and not game.postponed for each in schedules for game in each.games
            )
            again = game_day and timed is not None
            pulls.extend(transactions.planned(day, start, end, reference_rules, season, again))
    if gap_rules is not None and not over:
        held = existing.pulls if existing is not None else ()
        try:
            pulls.extend(watch.planned(paths, day, schedules, gap_rules, start, end, pulls, held))
        except Exception as error:
            # The watch reads the whole season's files. Whatever it trips over there, the day's own
            # pulls are still planned and fetched, and the caller is told.
            if gap_problem is None:
                raise
            gap_problem(f"{type(error).__name__}: {error}")
    had_odds = existing is not None and any(pull.source == odds.SOURCE for pull in existing.pulls)
    if odds_rules is not None and (not over or had_odds):
        pulls.extend(odds_pulls(paths, day, schedules, odds_rules, assume_from=now if over else None))

    def planned() -> DayPlan:
        if write:
            return plans.write_plan(paths, day, pulls, settled, now)
        return plans.merged(plans.read_plan(paths, day), day, pulls, settled, now)

    plan = planned()
    age = (collecting_day(now, rules) - day).days
    if odds_rules is not None and over and had_odds and age <= odds_rules.buy_back_days:
        bought = buy_backs(paths, plan, rules, now)
        if bought:
            pulls.extend(bought)
            plan = planned()
    return plan


def judge(
    paths: Paths, pull: PlannedPull, attempts: Sequence[Attempt], rules: DailySettings, now: datetime
) -> Standing:
    """Work out where a pull stands, from its tries and from what the archive holds."""
    charges = [attempt.credits for attempt in attempts if attempt.credits is not None]
    standing = _judge(paths, pull, attempts, rules, now)
    return replace(standing, credits=sum(charges)) if charges else standing


def _counts_as_turned_down(pull: PlannedPull, attempt: Attempt) -> bool:
    """Whether a try got an answer that failed its check and counts as the source's own.

    The Odds API charges for an answer, whatever it is worth, and asking again would be charged again. An
    answer it charged nothing for, such as an error page from a machine in front of it, says nothing about
    the snapshot. Such a try is a failure like any other: it is made again while there is time, and a
    snapshot that got nothing else was missed and is bought back.

    A source that says it has no such file counts too, for a file that is asked for until it comes. A
    poll and an injury report have set times for asking again.
    """
    if attempt.absent:
        return pull.expires_at is None and not pull.retry_at
    if attempt.result != Result.REJECTED:
        return False
    return pull.source != odds.SOURCE or bool(attempt.credits)


def _judge(
    paths: Paths, pull: PlannedPull, attempts: Sequence[Attempt], rules: DailySettings, now: datetime
) -> Standing:
    tried = sum(attempt.tries for attempt in attempts)
    held = [attempt for attempt in attempts if attempt.path and (paths.archive / attempt.path).is_file()]

    saved = [attempt for attempt in held if attempt.result == Result.SAVED]
    if saved:
        return Standing(Status.DONE, tried, finished_at=saved[-1].at)
    if pull.reason in watch.ASKS_AGAIN:
        # A pull that asks again is settled by the first answer its day has, whichever pull fetched it.
        answer = watch.answered(paths, pull)
        if answer is not None:
            status = Status.UNAVAILABLE if answer.rejected else Status.DONE
            return Standing(status, tried, answer.rejected or None, finished_at=answer.fetched_at)
    if pull.game_date is not None and pull.expires_at is None:
        # A file that stays available counts however it was fetched, such as by `swish collect games`.
        copy = saved_copy(paths, pull.archive_pull())
        if copy is not None and (pull.not_before is None or copy.fetched_at >= pull.not_before):
            return Standing(Status.DONE, tried, finished_at=copy.fetched_at)
    same = [attempt for attempt in held if attempt.result == Result.UNCHANGED]
    if same:
        return Standing(Status.UNCHANGED, tried, finished_at=same[-1].at)

    last_error = next((attempt.detail for attempt in reversed(attempts) if attempt.detail), None)
    turned_down = [attempt for attempt in attempts if _counts_as_turned_down(pull, attempt)]
    absent = [attempt for attempt in attempts if attempt.absent]
    if pull.expires_at is not None and now >= pull.expires_at:
        # The source was reached and never had it, or was never reached in time.
        status = Status.UNAVAILABLE if turned_down or absent else Status.MISSED
        return Standing(status, tried, last_error, finished_at=pull.expires_at)

    last = attempts[-1] if attempts else None
    if last is not None and last.absent and last not in turned_down:
        if pull.retry_at:
            # Still not there at the last time set for asking: the source has nothing for it.
            if last.at >= pull.retry_at[-1]:
                return Standing(Status.UNAVAILABLE, tried, last_error, finished_at=last.at)
            again = next(time for time in pull.retry_at if time > last.at)
            return Standing(Status.FAILED, tried, last_error, next_try_at=again)
        # A poll that found nothing. The next poll asks again, so this one waits out its time.
        return Standing(Status.FAILED, tried, last_error)
    if turned_down:
        # Given up once it is turned down again a day or more after the first time. The last try decides
        # it, not the clock, so a pull is never given up on without a try a day later.
        give_up_from = turned_down[0].at + timedelta(seconds=rules.give_up_after_seconds)
        if pull.expires_at is None and turned_down[-1].at >= give_up_from:
            return Standing(Status.UNAVAILABLE, tried, last_error, finished_at=turned_down[-1].at)
        wait = pull.retry_turned_down_seconds or rules.retry_turned_down_seconds
        again = turned_down[-1].at + timedelta(seconds=wait)
        return Standing(
            Status.FAILED, tried, last_error, next_try_at=max(again, pull.due_at), turned_down=True
        )
    # A pull whose saved file has since been deleted has tries and no failure. It is simply due again.
    failed = any(attempt.result in (Result.FAILED, Result.REJECTED) for attempt in attempts)
    return Standing(Status.FAILED if failed else Status.PENDING, tried, last_error, next_try_at=pull.due_at)


def standings(paths: Paths, plan: DayPlan, rules: DailySettings, now: datetime) -> dict[str, Standing]:
    """Where each pull of a plan stands, by the pull's key."""
    attempts = plans.read_attempts(paths, plan.day)
    return {
        pull.key: judge(paths, pull, attempts.get(pull.pull_id, []) if pull.pull_id else [], rules, now)
        for pull in plan.pulls
    }


def is_complete(paths: Paths, plan: DayPlan, rules: DailySettings, now: datetime) -> bool:
    """Whether a day needs nothing more: its plan is settled and every pull is at its final status."""
    return plan.settled and all(each.status.final for each in standings(paths, plan, rules, now).values())


def first_open_day(paths: Paths, today: date, rules: DailySettings, now: datetime) -> date:
    """The first day that isn't complete, which is where a run starts. Today, if every day before is.

    Days within ``recheck_days`` are checked against the archive, so a file deleted in that time is
    found. An older day is taken at its plan file's word.
    """
    planned = plans.days(paths)
    if not planned:
        return today
    day = planned[0]
    while day < today:
        plan = plans.read_plan(paths, day)
        if plan is None:
            return day
        recent = (today - day).days <= rules.recheck_days
        if not (is_complete(paths, plan, rules, now) if recent else plan.complete):
            return day
        day += timedelta(days=1)
    return today


def host_of(pull: PlannedPull) -> str:
    """The host a planned pull is fetched from, as config/collectors.toml names it."""
    hosts = {
        nba.LIVE_SOURCE: nba.LIVE_HOST,
        nba.INJURY_SOURCE: nba.INJURY_HOST,
        nba.OFFICIALS_SOURCE: nba.OFFICIALS_HOST,
        odds.SOURCE: odds.HOST,
    }
    # The game files and the lineups file both come from stats.nba.com.
    return hosts.get(pull.source, nba.STATS_HOST)


def job_for(paths: Paths, pull: PlannedPull, event_id: str | None = None) -> Job:
    """The job that carries out a planned pull.

    A props pull needs The Odds API's ID for its game. Given none, it is looked up in the day's saved
    game-line responses.
    """
    if pull.collector == odds.COLLECTOR:
        if pull.endpoint == odds.PROPS and event_id is None:
            event_id = _event_id(paths, pull)
        job = odds.job_for_pull(pull, event_id)
    elif pull.collector == schedule.COLLECTOR:
        job = schedule.job(paths)
    elif pull.collector == games.COLLECTOR:
        job = games.job_for_pull(pull)
    elif pull.collector == injuries.COLLECTOR:
        job = injuries.job_for_pull(pull)
    elif pull.collector == lineups.COLLECTOR:
        job = lineups.job_for_pull(pull)
    elif pull.collector == referees.COLLECTOR:
        job = referees.job_for_pull(pull)
    elif pull.collector == reference.COLLECTOR:
        job = reference.job_for_pull(pull)
    elif pull.collector == transactions.COLLECTOR:
        job = transactions.job_for_pull(pull)
    else:
        raise CollectorError(
            f'The plan names a collector called "{pull.collector}", which swish doesn\'t have.'
        )
    filed = replace(job.pull, pull_id=pull.pull_id, slot_at=pull.slot_at, reason=pull.reason)
    return replace(job, pull=filed)


def _event_id(paths: Paths, pull: PlannedPull) -> str | None:
    if pull.season is None or pull.game_date is None or pull.game_id is None:
        return None
    playing = [
        game
        for each in schedule.load_all(paths)
        for game in each.games
        if game.game_id == pull.game_id and game.day == pull.game_date
    ]
    listed = odds.listings(paths, pull.season, pull.game_date, playing).get(pull.game_id)
    return listed.event_id if listed is not None else None


def attempt_of(outcome: Outcome, pull_id: int, at: datetime) -> Attempt | None:
    """The line an outcome adds to the attempts file. A job that was never tried adds none."""
    if outcome.result is Result.STOPPED or outcome.tries < 1:
        return None
    companion = outcome.companion
    return Attempt(
        pull_id=pull_id,
        at=at,
        result=outcome.result.value,
        detail=outcome.detail,
        path=companion.path if companion is not None else None,
        file_id=companion.file_id if companion is not None else None,
        tries=outcome.tries,
        absent=outcome.absent,
        credits=odds.charged(outcome.headers) if outcome.job.pull.source == odds.SOURCE else None,
    )


def record(paths: Paths, day: date, pull_id: int, outcome: Outcome, at: datetime) -> None:
    """Write down how a try at one of a day's pulls ended: a line in the day's attempts file, and for
    an odds call the credit counts it came back with."""
    attempt = attempt_of(outcome, pull_id, at)
    if attempt is not None:
        plans.record_attempt(paths, day, attempt)
    if outcome.job.pull.source == odds.SOURCE:
        odds.note_credits(paths, outcome.headers, at)
