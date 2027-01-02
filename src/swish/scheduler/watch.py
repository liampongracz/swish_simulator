"""The watch job's checks: what is wrong at this minute.

The react lane runs these every minute. Each check reads files only, so the watch works when the
database doesn't, and each returns the problems it found. ``alerts.record`` opens an alert for a new
problem and closes the alert of one that is no longer found.

- **A lane stopped:** cron hasn't started it for five minutes, while this lane is being started.
- **A daily job gave up:** it failed its last retry and is left until the next morning.
- **A job due every minute keeps failing.**
- **No source can be reached:** at least two hosts have failed since any host last answered. On a
  game day this goes to the phone once it has lasted an hour, as one alert. The hour is counted from the
  first of those failures, and not from the last answer: nothing is asked for between the morning's
  collect run and the first pulls of 9 AM, and that says nothing about the network. Nothing can be sent
  while it lasts, so the alert stays open until the phone has been told, and then says when it was over.
  The problems that follow from it, such as a missed snapshot, are kept for the morning message, so
  an hour without a network sends one alert.
- **A host has been stopped for three hours,** not counting the time that nothing could be reached.
- **A labeled odds snapshot was missed.** One kept for the morning message stays open until that has
  gone, though the day it was planned for ends at 6 AM.
- **Odds credits are under the reserve.**
- **The disk is nearly full.**
- **A parser couldn't read a file** that was fetched in the last day.
- **A run failed its pricing checks** when the odds came in, in the last hour: the pricer's job
  ended partial. It is sent at once, as the run's numbers can't be trusted.
- **A scored run was missed or failed,** or a news run failed, in the last day. A scored run speaks at
  once: it is one of the three the day is scored by. A news run waits for the morning, since the run
  after it puts it right.
- **A run has waited too long to start:** the run lane is stopped, or slower than the queue fills.

The last two read the queue from the file request_runs writes each minute.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from swish.collectors import planner, plans
from swish.collectors.hosts import HostState
from swish.collectors.sources import odds
from swish.common import EASTERN, LANES, Runtime, files
from swish.parsers import standing as parsers
from swish.scheduler import awake, due, lanes, phone, queue, run_log
from swish.scheduler.alerts import Alert, Book, Level, Problem
from swish.scheduler.run_log import Run

# The watch job runs every minute. A longer gap than this since its last run means the laptop slept
# or a deploy held the lanes, and the other lanes' heartbeats are old for that reason alone.
WATCH_GAP = timedelta(minutes=2)
# A job due every minute that has left no failure for this long has worked in between.
_GAP = timedelta(minutes=3)
# A job that needs the network isn't a problem of its own until the network has been back for this long. It
# is a minute more than the gap, since a try that began without a network can fail after the first answer.
_BACK_FOR = _GAP + timedelta(minutes=1)
# The jobs due every minute that reach outside the laptop, by the names the jobs file gives them.
_NEED_THE_NETWORK = ("timed_pulls", "pulse")
# A pricing that failed its checks is told of while it is this recent.
PRICING_WINDOW = timedelta(hours=1)
UNREACHABLE = "sources_unreachable"
# How an alert begins that tells of a time without a network after it is over.
OVER = "No source answered from"

Check = Callable[[Runtime, datetime, Book], list[Problem]]


def _open(book: Book, key: str) -> Alert | None:
    """The open alert for a problem. None if this is the first minute it is seen."""
    return next((alert for alert in book.open_alerts() if alert.key == key), None)


def _clock(at: datetime) -> str:
    return f"{at.astimezone(EASTERN):%-I:%M %p}"


def lane_stopped(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    limit = timedelta(minutes=runtime.settings.jobs.alerts.lane_stopped_minutes)
    found = []
    for lane in LANES:
        beat = lanes.heartbeat(runtime.paths, lane)
        # A lane that has never started here is the doctor's to report: the crontab has no line for it.
        if beat is None or now - beat.at <= limit:
            continue
        found.append(
            Problem(
                f"lane_stopped/{lane}",
                "now",
                f"Cron hasn't started the {lane} lane since {_clock(beat.at)}, while the other lanes are "
                "starting. `uv run swish doctor` checks the crontab lines and `uv run swish cron "
                "install` puts them back.",
            )
        )
    return found


def _last_error(runs: list[Run]) -> str:
    said = next((run.message for run in reversed(runs) if run.failed and run.message), None)
    return f" It said: {said}" if said else ""


def job_gave_up(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    jobs = runtime.settings.jobs
    runs = run_log.read(runtime.paths, due.earliest_day(jobs, now))
    first_day = run_log.first_day(runtime.paths, now.astimezone(EASTERN).date(), record=False)
    found = []
    for step in due.daily_steps(jobs, runs, now, first_day):
        if step.standing != "given_up":
            continue
        its_runs = [run for run in runs if (run.job_name, run.target) == (step.job_name, step.target)]
        found.append(
            Problem(
                f"job_gave_up/{step.job_name}/{step.target}",
                "now",
                f"{step.job_name} failed for {step.target} and is left until tomorrow morning."
                f"{_last_error(its_runs)} To try it now: `uv run swish live run {step.job_name} "
                f"--date {step.target}`.",
                job_name=step.job_name,
                target=str(step.target),
            )
        )
    return found


def _failing_since(runs: list[Run], now: datetime) -> datetime | None:
    """When a job's unbroken run of failures began. None if its last run worked.

    A minute that works leaves no line in the run log, so a gap of more than a few minutes between
    two failures, or since the last one, means the job worked in between.
    """
    since = None
    later = now
    for run in sorted(runs, key=lambda run: run.started_at, reverse=True):
        if not run.failed or later - (run.finished_at or run.started_at) > _GAP:
            break
        since = later = run.started_at
    return since


def job_failing(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    jobs = runtime.settings.jobs
    # Far enough back to see a failure that began a while before the alert is due. Once it is open, from
    # before it opened, so that it goes on naming the time the failures began. A time that moved would
    # change the alert each minute, and send each change to the database.
    back = timedelta(minutes=jobs.alerts.job_failing_minutes) + timedelta(hours=1)
    opened = [alert.opened_at for alert in book.open_alerts() if alert.family == "job_failing"]
    earliest = min([now, *opened]) - back
    runs = [
        run
        for run in run_log.read(runtime.paths, earliest.astimezone(EASTERN).date())
        if run.target is None and run.started_at >= earliest
    ]
    # A job that works again leaves no line of it, so it counts as failing for a while after the network
    # is back.
    no_network = _unreachable(runtime, now, book) or any(
        now - ended <= _BACK_FOR for _, ended in _outages(book, now)
    )
    found = []
    for name, job in jobs.jobs.items():
        if job.due != "every_minute":
            continue
        its_runs = [run for run in runs if run.job_name == name]
        since = _failing_since(its_runs, now)
        if since is None or now - since < timedelta(minutes=jobs.alerts.job_failing_minutes):
            continue
        # These fail every minute that the network is down, which is one problem, not three.
        level: Level = "morning" if no_network and name in _NEED_THE_NETWORK else "now"
        found.append(
            Problem(
                f"job_failing/{name}",
                level,
                f"{name} has failed every time since {_clock(since)}.{_last_error(its_runs)} "
                "`uv run swish live status` shows its runs.",
                job_name=name,
            )
        )
    return found


def _host_states(runtime: Runtime) -> dict[str, HostState]:
    states = {}
    for host in runtime.settings.collectors.hosts:
        try:
            states[host] = HostState.from_json(runtime.paths.host_state_file(host).read_text())
        except OSError:
            continue
    return states


def _failing(state: HostState, now: datetime) -> bool:
    """Whether a host is failing: it has failed since it last worked, or it was stopped and hasn't
    been asked since the stop ended."""
    if state.failures_in_a_row > 0:
        return True
    if state.stopped_until is None:
        return False
    return state.stopped_until > now or (
        state.last_request_at is not None and state.last_request_at <= state.stopped_until
    )


def _stopped(state: HostState, now: datetime) -> bool:
    """Whether a host is stopped, or has kept failing since a stop ended."""
    return state.stopped_until is not None and _failing(state, now)


def note_answers(runtime: Runtime, now: datetime, book: Book) -> None:
    """Keep in the book when a host last answered. A host's file holds only its last request, so once
    it fails, the time it last worked is known only because the watch saw it the minute before."""
    working = [
        state.last_request_at
        for state in _host_states(runtime).values()
        if state.last_request_at is not None and not _failing(state, now)
    ]
    book.answered_at = max([*working, *([book.answered_at] if book.answered_at else [])], default=None)


def _failures_since_an_answer(runtime: Runtime, now: datetime, book: Book) -> list[datetime]:
    """When each host that has failed since any host last answered was last asked."""
    return [
        state.last_request_at
        for state in _host_states(runtime).values()
        if state.last_request_at is not None
        and _failing(state, now)
        and (book.answered_at is None or state.last_request_at > book.answered_at)
    ]


def _unreachable(runtime: Runtime, now: datetime, book: Book) -> bool:
    """Whether no source can be reached: at least two hosts have failed since any host last answered.

    One host that fails says nothing about the network, and a host that worked this morning and
    hasn't been asked since says nothing about it either.
    """
    return len(_failures_since_an_answer(runtime, now, book)) >= 2


def _span(alert: Alert, now: datetime) -> tuple[datetime, datetime]:
    """The time without a network that an alert is for: from the first failure to the first answer after.

    The alert keeps both in its target, as two times with a slash between them. One that is still
    going on has only the first.
    """
    began, _, ended = (alert.target or "").partition("/")
    try:
        start = datetime.fromisoformat(began)
    except ValueError:
        start = alert.opened_at
    try:
        end = datetime.fromisoformat(ended)
    except ValueError:
        end = alert.closed_at or now
    return start, end


def _outages(book: Book, now: datetime, told_only: bool = False) -> list[tuple[datetime, datetime]]:
    """The times without a network that the book knows of. With ``told_only``, only those that went,
    or are going, to the phone as an alert of their own."""
    return [
        _span(alert, now)
        for alert in book.alerts
        if alert.key == UNREACHABLE and (alert.level == "now" or not told_only)
    ]


def sources_unreachable(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    alert = _open(book, UNREACHABLE)
    if not _unreachable(runtime, now, book):
        # It is over. Nothing could be sent while it lasted, so an alert that was due to go to the
        # phone and never went is kept open until it has, saying when it was over.
        if alert is None or alert.level != "now" or alert.sent_at is not None or not phone.set_up(runtime):
            return []
        if alert.message.startswith(OVER):
            return [Problem(UNREACHABLE, "now", alert.message, target=alert.target)]
        began, _ = _span(alert, now)
        return [
            Problem(
                UNREACHABLE,
                "now",
                f"{OVER} {_clock(began)} to {_clock(now)}, so the pulls due then were not made. The "
                "morning message lists what was missed, and the next morning's collect step buys the "
                "game lines back where it can.",
                target=f"{began.isoformat()}/{now.isoformat()}",
            )
        ]
    # Kept from the first minute it is seen: a host that is asked again and fails has a newer request.
    began = _span(alert, now)[0] if alert else min(_failures_since_an_answer(runtime, now, book))
    span = timedelta(minutes=runtime.settings.jobs.alerts.unreachable_minutes)
    game_day = awake.last_timed_pull(runtime, now) is not None
    level: Level = "now" if game_day and now - began >= span else "morning"
    return [
        Problem(
            UNREACHABLE,
            level,
            f"No source has answered since {_clock(began)}, so nothing is being collected. Check the "
            "laptop's network. The pulls that can still be made are made when it is back.",
            target=began.isoformat(),
        )
    ]


def host_stopped(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    span = timedelta(hours=runtime.settings.jobs.alerts.host_stopped_hours)
    no_network = _unreachable(runtime, now, book)
    outages = _outages(book, now)
    found = []
    for host, state in _host_states(runtime).items():
        if not _stopped(state, now):
            continue
        key = f"host_stopped/{host}"
        alert = _open(book, key)
        since = alert.opened_at if alert is not None else now
        # The time nothing could be reached doesn't count towards its three hours. The rest does, before
        # it and after, so a minute without a network doesn't put off an alert that is nearly due.
        without = sum((max(end - max(began, since), timedelta(0)) for began, end in outages), timedelta(0))
        if no_network:
            level: Level = "morning"
        else:
            level = "now" if now - since - without >= span else "log"
        found.append(
            Problem(
                key,
                level,
                f"{host} has failed every request since {_clock(since)}, and swish is leaving it alone "
                "between tries. `uv run swish live collect plan` shows what is waiting for it.",
                target=host,
            )
        )
    return found


def _missed_before(now: datetime, book: Book, day: date) -> list[Problem]:
    """The snapshots missed on the days before ``day``, until this morning's message has listed them. The
    collecting day turns at 6 AM and the message goes at 7:30, so without this it would never name one."""
    if book.morning_message_for == now.astimezone(EASTERN).date():
        return []
    return [
        Problem(alert.key, alert.level, alert.message, job_name=alert.job_name, target=alert.target)
        for alert in book.open_alerts()
        if alert.family == "snapshot_missed" and alert.target != str(day)
    ]


def snapshot_missed(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    rules = runtime.settings.collectors.daily
    day = planner.collecting_day(now, rules)
    before = _missed_before(now, book, day)
    plan = plans.read_plan(runtime.paths, day)
    if plan is None:
        return before
    labeled = [pull for pull in plan.pulls if pull.labeled and pull.timed and pull.source == odds.SOURCE]
    if not labeled:
        return before
    standings = planner.standings(runtime.paths, plan, rules, now)
    no_network = _unreachable(runtime, now, book)
    told = _outages(book, now, told_only=True)
    found = []
    for pull in labeled:
        if standings[pull.key].status is not planner.Status.MISSED:
            continue
        # A snapshot lost to a time without a network is that problem's to tell, not one more alert. That
        # time begins with a failure, which may be this pull's own, a moment after it was due.
        until = pull.expires_at or pull.due_at
        covered = any(began <= until and pull.due_at <= ended for began, ended in told)
        level: Level = "morning" if no_network or covered else "now"
        game = f" for {pull.label.split('_')[0]}" if pull.label else ""
        found.append(
            Problem(
                f"snapshot_missed/{day}/{pull.pull_id}",
                level,
                f"The labeled odds snapshot due at {_clock(pull.due_at)}{game} was missed. The next "
                "morning's collect step buys the game lines back where it can.",
                job_name="timed_pulls",
                target=str(day),
            )
        )
    return [*before, *found]


def credits_low(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    left = odds.read_credits(runtime.paths)
    reserve = runtime.settings.collectors.odds.reserve_credits
    if left is None or left.remaining >= reserve:
        return []
    return [
        Problem(
            "credits_low",
            "now",
            f"The Odds API says {left.remaining:,} credits remain, under the reserve of {reserve:,}. "
            "Until there are more, only the labeled snapshots and the props are bought.",
        )
    ]


def disk_low(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    least = runtime.settings.jobs.alerts.min_free_gb
    free = files.free_gb(runtime.paths.data)
    if free >= least:
        return []
    return [
        Problem(
            "disk_low",
            "now",
            # Rounded down, so that it is never said to be the very number it is under.
            f"{int(free)} GB of disk is free, under the {least} GB the collectors and the database need.",
        )
    ]


# What each parser calls its files, for a message.
_FILES = {
    "transactions": "copy of the transaction log",
    "injury_reports": "injury report",
    "referees": "copy of the referee page",
    "lineups": "copy of the lineups file",
    "odds": "odds response",
}


def parse_failed(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    """A file fetched in the last day that its parser couldn't read, from the list the parsers keep
    in a file. A pre-game file and the transaction log are wanted today, so they speak at once. The others
    wait for the morning."""
    problems = []
    for failed in parsers.read_failures(runtime.paths):
        thing = _FILES.get(failed.parser, f"{failed.parser} file")
        several = thing.replace("copy of", "copies of") if thing.startswith("copy of") else f"{thing}s"
        count = f"{failed.files:,} {several}" if failed.files != 1 else f"1 {thing}"
        newest = "It is" if failed.files == 1 else "The newest is"
        problems.append(
            Problem(
                f"parse_failed/{failed.parser}",
                "now" if failed.parser in parsers.PREGAME else "morning",
                f"{count} fetched in the last day couldn't be read, so nothing of "
                f"{'it' if failed.files == 1 else 'them'} is in the tables. {newest} {failed.newest}: "
                f"{failed.error or 'no reason was kept'}",
            )
        )
    return problems


def pricing_failed(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    """A pricer job that ended partial in the last hour: a run it priced failed its checks, and
    nothing of that pricing was written."""
    since = now - PRICING_WINDOW
    runs = [
        run
        for run in run_log.read(runtime.paths, since.astimezone(EASTERN).date())
        if run.started_at >= since and run.status == "partial"
    ]
    found = []
    for name, job in sorted(runtime.settings.jobs.jobs.items()):
        if job.command[:1] != ["pricer"]:
            continue
        its_runs = sorted((run for run in runs if run.job_name == name), key=lambda run: run.started_at)
        if not its_runs:
            continue
        newest = its_runs[-1]
        said = f" It said: {newest.message}" if newest.message else ""
        found.append(
            Problem(
                f"pricing_failed/{name}",
                "now",
                f"{name} priced a run that failed its checks at {_clock(newest.started_at)}, so that "
                f"pricing wasn't written.{said} `uv run swish live status` shows its runs.",
                job_name=name,
            )
        )
    return found


def _game_run(found: dict[str, object]) -> str:
    kind = str(found["kind"]).replace("_", "-")
    return f"The {kind} run of game {found['game_id']}"


def run_went_wrong(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    """A run that was missed, or that failed, in the last hours, from the queue's file. Each is told
    of once, by its request. A what-if run isn't among them: who asked for it sees how it ended."""
    summary = queue.read_summary(runtime.paths)
    problems = []
    for found in (summary or {}).get("gone_wrong", []):
        if found["kind"] == queue.WHAT_IF:
            continue
        scored = found["kind"] in queue.SCORED
        missed = found["status"] == queue.MISSED
        said = found.get("message") or "No reason was kept."
        after = (
            "It is left out of live scoring, and a news run shows what is current."
            if missed
            else "`uv run swish live status` shows the queue, and the run lane's log has the rest."
        )
        problems.append(
            Problem(
                f"run_went_wrong/{found['request_id']}",
                "now" if scored else "morning",
                f"{_game_run(found)} {'was missed' if missed else 'failed'}. {said} {after}",
                target=str(found["game_id"]),
            )
        )
    return problems


def queue_waiting(runtime: Runtime, now: datetime, book: Book) -> list[Problem]:
    """Requests that still wait longer after they were due to start than a run of their kind may, from
    the queue's file. A scored run may wait less long than a news run, which goes behind it."""
    summary = queue.read_summary(runtime.paths)
    alerts = runtime.settings.jobs.alerts

    def is_late(found: dict[str, Any]) -> bool:
        minutes = alerts.scored_wait_minutes if found["kind"] in queue.SCORED else alerts.queue_wait_minutes
        return now - datetime.fromisoformat(found["due_at"]) > timedelta(minutes=minutes)

    late = [
        found
        for found in (summary or {}).get("open", [])
        if found["status"] == queue.WAITING and is_late(found)
    ]
    if not late:
        return []
    oldest = min(late, key=lambda found: datetime.fromisoformat(found["due_at"]))
    since = datetime.fromisoformat(oldest["due_at"])
    count = "1 run has" if len(late) == 1 else f"{len(late)} runs have"
    return [
        Problem(
            "queue_waiting",
            "now",
            f"{count} waited too long to start. The oldest is {_game_run(oldest).lower()}, due at "
            f"{_clock(since)}. A scored run should start within {alerts.scored_wait_minutes} minutes and "
            f"a news run within {alerts.queue_wait_minutes}. The run lane is stopped or slow: "
            "`uv run swish live status` shows it.",
        )
    ]


CHECKS: dict[str, Check] = {
    "lane_stopped": lane_stopped,
    "job_gave_up": job_gave_up,
    "job_failing": job_failing,
    UNREACHABLE: sources_unreachable,
    "host_stopped": host_stopped,
    "snapshot_missed": snapshot_missed,
    "credits_low": credits_low,
    "disk_low": disk_low,
    "parse_failed": parse_failed,
    "pricing_failed": pricing_failed,
    "run_went_wrong": run_went_wrong,
    "queue_waiting": queue_waiting,
}


def look(runtime: Runtime, now: datetime, book: Book) -> tuple[list[Problem], set[str], list[str]]:
    """Run every check. Returns the problems found, the families that were checked, and a line for
    each check that broke. A check that breaks leaves its alerts as they are.
    """
    found: list[Problem] = []
    checked: set[str] = set()
    broke: list[str] = []
    asleep = book.watched_at is not None and now - book.watched_at > WATCH_GAP
    note_answers(runtime, now, book)
    for family, check in CHECKS.items():
        if family == "lane_stopped" and (asleep or book.watched_at is None):
            # The lanes have only just started again, so their heartbeats say nothing yet.
            continue
        try:
            found.extend(check(runtime, now, book))
        except Exception as error:
            # One broken check must not stop the others, or keep an alert from going out.
            broke.append(f"The {family} check broke: {type(error).__name__}: {error}")
            continue
        checked.add(family)
    return found, checked, broke
