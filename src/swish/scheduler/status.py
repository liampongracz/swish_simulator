"""What `swish status` shows: the lanes, today's runs, the daily jobs that are not done, the run queue,
the open problems and the outside watcher's signals.

It only reads the files the lanes write, so it works while every lane is busy and never waits for the
database.
"""

from collections import Counter
from datetime import datetime, timedelta

from swish.collectors import planner
from swish.common import EASTERN, LANE_SILENT_AFTER, LANES, Runtime, held
from swish.db import RECORD_WAIT_SECONDS, SLOW_VISIT_SECONDS, visit_log
from swish.scheduler import alerts, due, lanes, phone, pulse, queue, run_log
from swish.scheduler.run_log import Run

# How many of the day's slow visitors to the database are named.
SLOW_NAMED = 5


def _ago(span: timedelta) -> str:
    seconds = int(span.total_seconds())
    if seconds < 90:
        return f"{seconds} seconds ago"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 172800:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


def _took(run: Run, now: datetime) -> str:
    seconds = int(((run.finished_at or now) - run.started_at).total_seconds())
    return f"{seconds} s" if seconds < 120 else f"{round(seconds / 60)} min"


def _lane_lines(runtime: Runtime, runs: list[Run], now: datetime) -> list[str]:
    lines = ["Lanes"]
    for lane in LANES:
        notes: list[str] = []
        beat = lanes.heartbeat(runtime.paths, lane)
        if beat is None:
            notes.append("never started here")
        else:
            notes.append(f"last started {_ago(now - beat.at)}")
            if now - beat.at > LANE_SILENT_AFTER:
                notes.append("NOT BEING STARTED")
        if lanes.paused(runtime.paths, lane):
            notes.append("paused")
        working = [run for run in runs if run.lane == lane and run.status == "running"]
        for run in working:
            notes.append(f"running {run.job_name} for {_took(run, now)}")
        lines.append(f"  {lane:<6} {', '.join(notes)}")
    return lines


def _run_line(run: Run, now: datetime) -> str:
    started = run.started_at.astimezone(EASTERN)
    name = run.job_name if run.target is None else f"{run.job_name} for {run.target.isoformat()}"
    parts = [f"  {started:%H:%M}  {name:<44} {run.status:<9} {_took(run, now):>7}"]
    if run.attempt > 1:
        parts.append(f"try {run.attempt}")
    if run.rows_written is not None:
        parts.append(f"{run.rows_written} rows")
    if run.message:
        parts.append(run.message)
    return "  ".join(parts)


def _step_line(step: due.Step) -> str | None:
    name = f"{step.job_name} for {step.target.isoformat() if step.target else ''}"
    match step.standing:
        case "due":
            return f"  {name}: due now, try {step.attempt}"
        case "running":
            return f"  {name}: running"
        case "waiting" if step.retry_at is not None:
            return f"  {name}: failed, to be tried again at {step.retry_at.astimezone(EASTERN):%H:%M}"
        case "waiting":
            return f"  {name}: waits for {step.held_by}"
        case "given_up":
            return f"  {name}: failed and given up until its time comes round again"
        case "skipped" | "to_skip":
            return f"  {name}: skipped, because {step.held_by} did not succeed"
    return None


def _database_lines(runtime: Runtime, now: datetime) -> list[str]:
    """Today's long waits for the database and slow visits to it. Nothing on a day without any."""
    notes = visit_log.read(runtime.paths, now.astimezone(EASTERN).date())
    if not notes:
        return []
    lines = ["", "Database"]
    waits = [note for note in notes if note.waited_seconds >= RECORD_WAIT_SECONDS]
    slow = [note for note in notes if note.held_seconds > SLOW_VISIT_SECONDS]
    if waits:
        longest = max(waits, key=lambda note: note.waited_seconds)
        lines.append(
            f"  {_count(len(waits), 'wait')} of a second or more today. The longest was "
            f"{longest.waited_seconds:.1f} s, by {longest.who}, "
            f"waiting for {longest.waited_for or 'a program that did not say'}."
        )
    if slow:
        slowest = max(slow, key=lambda note: note.held_seconds)
        lines.append(
            f"  {_count(len(slow), 'visit')} over {SLOW_VISIT_SECONDS:g} seconds today. The slowest was "
            f"{slowest.held_seconds:.1f} s, by {slowest.who}."
        )
        by_visitor = Counter((note.command, note.job, note.where) for note in slow)
        if len(by_visitor) > 1:
            lines.append("  Most of them:")
            for (command, job, where), count in by_visitor.most_common(SLOW_NAMED):
                worst = max(
                    (note for note in slow if (note.command, note.job, note.where) == (command, job, where)),
                    key=lambda note: note.held_seconds,
                )
                lines.append(f"    {count:>4,}  {worst.who}, up to {worst.held_seconds:.1f} s")
    return lines


_ENDED = (
    (queue.DONE, "made"),
    (queue.SKIPPED, "unchanged or dropped"),
    (queue.REPLACED, "replaced by a newer request"),
    (queue.MISSED, "missed"),
    (queue.FAILED, "failed"),
)


def queue_lines(runtime: Runtime, now: datetime) -> list[str]:
    """The run queue as request_runs last wrote it down: what waits, what runs, how today's requests
    ended, and the runs that were missed or failed in the last hours. Nothing before the first
    request."""
    summary = queue.read_summary(runtime.paths)
    if summary is None:
        return []
    written = datetime.fromisoformat(summary["written_at"])
    lines = ["", f"Run queue, as of {_ago(now - written)}"]
    for found in summary["open"]:
        kind = str(found["kind"]).replace("_", "-")
        due_at = datetime.fromisoformat(found["due_at"]).astimezone(EASTERN)
        lines.append(f"  {found['status']:<8} the {kind} run of game {found['game_id']}, due {due_at:%H:%M}")
    if not summary["open"]:
        lines.append("  nothing waiting")
    today = summary["today"]
    ended = [f"{today[status]} {word}" for status, word in _ENDED if today.get(status)]
    if ended:
        lines.append(f"  Today: {', '.join(ended)}.")
    for found in summary["gone_wrong"]:
        kind = str(found["kind"]).replace("_", "-")
        lines.append(
            f"  {found['status']:<8} the {kind} run of game {found['game_id']}: "
            f"{found.get('message') or 'no reason was kept'}"
        )
    return lines


def alert_lines(runtime: Runtime, now: datetime) -> list[str]:
    """The problems that are open, the oldest first, and whether they can reach the phone."""
    book = alerts.read(runtime.paths)
    found = ["Open problems"]
    for alert in sorted(book.open_alerts(), key=lambda alert: alert.opened_at):
        if alert.level == "log":
            continue
        sent = f"sent {_ago(now - alert.sent_at)}" if alert.sent_at else "not sent"
        where = "for the morning message" if alert.level == "morning" else sent
        found.append(f"  since {alert.opened_at.astimezone(EASTERN):%b %-d %H:%M}, {where}: {alert.message}")
    if len(found) == 1:
        found.append("  none")
    if not phone.set_up(runtime):
        found.append("  Pushover is not set up, so nothing reaches the phone.")
    return found


def healthchecks_lines(runtime: Runtime, now: datetime) -> list[str]:
    """When healthchecks.io last got each signal, and whether the game-day check is paused. The
    addresses and the key are never shown."""
    checks = runtime.settings.local.healthchecks
    if checks.morning_chain_url is None and checks.game_day_pulse_url is None:
        return ["Healthchecks: not set up."]
    state = pulse.read(runtime.paths)

    def signaled(at: datetime | None) -> str:
        if at is None:
            return "never signaled"
        return f"last signaled {at.astimezone(EASTERN):%b %-d %H:%M}, {_ago(now - at)}"

    morning = "not set up" if checks.morning_chain_url is None else signaled(state.morning_chain_at)
    if checks.game_day_pulse_url is None:
        game_day = "not set up"
    else:
        game_day = signaled(state.pulse_at)
        # The next game day's first signal starts the check again, and the day it was paused for stays
        # written down.
        daily = runtime.settings.collectors.daily
        if (
            state.paused_for is not None
            and state.pulse_at is not None
            and planner.collecting_day(state.pulse_at, daily) <= state.paused_for
        ):
            game_day += f", paused for {state.paused_for.isoformat()}"
    found = ["Healthchecks", f"  morning chain  {morning}", f"  game day       {game_day}"]
    if checks.game_day_pulse_url is not None and checks.api_key is None:
        found.append(
            "  No API key is set, so the game-day check can't be paused after the last tip and will email "
            "every evening."
        )
    return found


def lines(runtime: Runtime, now: datetime) -> list[str]:
    """The status report, a line at a time."""
    paths = runtime.paths
    jobs = runtime.settings.jobs
    today = now.astimezone(EASTERN).date()
    unreadable: list[str] = []
    runs = run_log.read(paths, due.earliest_day(jobs, now), unreadable)
    report = [f"{now.astimezone(EASTERN):%A %B %-d, %H:%M} Eastern, in {runtime.environment.value}", ""]
    if held(paths):
        report += [f"A deploy is holding the live copy: {paths.live_hold_file} exists.", ""]
    report += _lane_lines(runtime, runs, now)

    report += ["", "Runs today"]
    todays = [run for run in runs if run.started_at.astimezone(EASTERN).date() == today]
    report += [_run_line(run, now) for run in todays] or ["  none yet"]

    first_day = run_log.first_day(paths, today, record=False)
    open_steps = [_step_line(step) for step in due.daily_steps(jobs, runs, now, first_day)]
    report += ["", "Daily jobs not done"]
    report += [line for line in open_steps if line is not None] or ["  none"]
    report += queue_lines(runtime, now)
    report += ["", *alert_lines(runtime, now)]
    report += ["", *healthchecks_lines(runtime, now)]
    report += _database_lines(runtime, now)
    if unreadable:
        report += ["", "Lines of the run log that can't be read, and are passed over"]
        report += [f"  {where}" for where in unreadable]
    return report
