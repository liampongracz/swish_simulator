"""Keeping the laptop awake when there is work that can't wait.

macOS allows one repeating wake time, so a laptop that went back to sleep after the morning would have
nothing to wake it for the day's timed pulls. Five things hold it awake, all through the ``caffeinate``
tool, and all only on power with the lid open:

- **After the wake.** For a while after the wake time, so the morning chain and the day's plan can
  start.
- **On a game day.** From then until just after the day's last timed pull, which is around the last tip.
- **While a daily job waits for its turn.** One that is due, and one that failed and is tried again
  later. The morning's first pulls fail when the Wi-Fi is slow to come back after the wake, and a laptop
  that slept before the next try would miss the whole day.
- **Until the jobs it is told to stay for.** Those named under ``awake_for`` in the jobs file, from the
  wake to their time. They are how the morning message goes out on a day without games.
- **While a daily job runs.** A lane that is running one holds the laptop for as long as its program
  lives.

All but the last are the fetch lane's ``keep_awake`` job, which runs every minute and each time asks for
a little over two minutes. Nothing has to be tracked or stopped: when the job stops asking, the laptop is
free to sleep. On a computer without ``caffeinate`` none of this does anything.
"""

import os
import shutil
import subprocess
from datetime import datetime, time, timedelta

from swish.collectors import planner, plans
from swish.common import EASTERN, Runtime, is_paused
from swish.scheduler import due, run_log

# How long one start of the job holds the laptop. The next minute's start renews it.
HOLD_SECONDS = 150

_held_while_running = False


def last_timed_pull(runtime: Runtime, now: datetime) -> datetime | None:
    """When the last timed pull of the collecting day runs out, which is just after the last tip.

    None on a day without games, or before the day has a plan. The injury reports go on all night
    and are not counted.
    """
    day = planner.collecting_day(now, runtime.settings.collectors.daily)
    plan = plans.read_plan(runtime.paths, day)
    if plan is None:
        return None
    return max((pull.expires_at for pull in plan.pulls if pull.timed and pull.expires_at), default=None)


def _wake_on_the_day_of(runtime: Runtime, moment: datetime) -> datetime:
    """The morning wake of the day that ``moment`` falls on where the laptop is. The wake time is set in
    the laptop's own time zone, which is the one pmset uses."""
    local = moment.astimezone()
    wake_at = time.fromisoformat(runtime.settings.jobs.laptop.wake_at)
    return datetime.combine(local.date(), wake_at, tzinfo=local.tzinfo)


def reason_to_hold(runtime: Runtime, now: datetime) -> str | None:
    """Why the laptop should be awake now, in words for a person. None if it may sleep."""
    laptop = runtime.settings.jobs.laptop
    woke = _wake_on_the_day_of(runtime, now)
    if woke <= now < woke + timedelta(minutes=laptop.awake_after_wake_minutes):
        return f"it woke at {laptop.wake_at} for the morning's work"

    last = last_timed_pull(runtime, now)
    if last is not None:  # None is a day without games.
        until = last + timedelta(minutes=laptop.awake_after_last_pull_minutes)
        if now < until:
            return f"today has games, and the last timed pull runs out at {until.astimezone():%H:%M}"
    return _turn_to_come(runtime, now)


def _turn_to_come(runtime: Runtime, now: datetime) -> str | None:
    """The daily job the laptop has to be awake for next, in words. None when there is none.

    A paused lane's jobs hold nothing, since they aren't started however long the laptop waits."""
    jobs = runtime.settings.jobs
    today = now.astimezone(EASTERN).date()
    runs = run_log.read(runtime.paths, due.earliest_day(jobs, now))
    first_day = run_log.first_day(runtime.paths, today, record=False)
    for step in due.daily_steps(jobs, runs, now, first_day):
        if is_paused(runtime.paths, step.job.lane):
            continue
        if step.standing == "due":
            return f"{step.job_name} is due"
        if step.standing == "waiting" and step.retry_at is not None:
            return f"{step.job_name} is tried again at {step.retry_at.astimezone():%H:%M}"
    for name in jobs.laptop.awake_for:
        job = jobs.jobs[name]
        due_at = due.due_time(job, today)
        # The wake of the job's own day. West of Eastern the job's day begins the evening before, and the
        # wake of that evening's day is long past, so with it the laptop would be held all night.
        woke = _wake_on_the_day_of(runtime, due_at)
        if woke <= now < due_at and due.runs_on(job, today) and not is_paused(runtime.paths, job.lane):
            return f"{name} is due at {due_at.astimezone():%H:%M}"
    return None


def tool() -> str | None:
    """The caffeinate tool, which only macOS has."""
    return shutil.which("caffeinate")


def _start(command: list[str]) -> None:
    """Start caffeinate and leave it to run. It ends by itself."""
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def hold(seconds: int = HOLD_SECONDS) -> bool:
    """Ask macOS to stay awake for this long. Returns False on a computer that has no caffeinate."""
    caffeinate = tool()
    if caffeinate is None:
        return False
    # -i: no idle sleep. -s: no sleep at all while on power.
    _start([caffeinate, "-i", "-s", "-t", str(seconds)])
    return True


def hold_while_running() -> bool:
    """Ask macOS to stay awake for as long as this program lives. Asked once, however often called."""
    global _held_while_running
    caffeinate = tool()
    if caffeinate is None or _held_while_running:
        return False
    _start([caffeinate, "-i", "-s", "-w", str(os.getpid())])
    _held_while_running = True
    return True
