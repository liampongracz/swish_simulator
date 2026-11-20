"""Keeping the laptop awake when there is work that can't wait.

macOS allows one repeating wake time, so a laptop that went back to sleep after the morning would have
nothing to wake it for the day's timed pulls. Three things hold it awake, all through the ``caffeinate``
tool, and all only on power with the lid open:

- **After the wake.** For a while after the wake time, so the morning chain and the day's plan can
  start.
- **On a game day.** From then until just after the day's last timed pull, which is around the last tip.
- **While a daily job runs.** A lane that is running one holds the laptop for as long as its program
  lives.

The first two are the fetch lane's ``keep_awake`` job, which runs every minute and each time asks for a
little over two minutes. Nothing has to be tracked or stopped: when the job stops asking, the laptop is
free to sleep. On a computer without ``caffeinate`` none of this does anything.
"""

import os
import shutil
import subprocess
from datetime import datetime, time, timedelta

from swish.collectors import planner, plans
from swish.common import Runtime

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


def reason_to_hold(runtime: Runtime, now: datetime) -> str | None:
    """Why the laptop should be awake now, in words for a person. None if it may sleep."""
    laptop = runtime.settings.jobs.laptop
    # The wake time is set in the laptop's own time zone, which is the one pmset uses.
    local = now.astimezone()
    woke = datetime.combine(local.date(), time.fromisoformat(laptop.wake_at), tzinfo=local.tzinfo)
    if woke <= local < woke + timedelta(minutes=laptop.awake_after_wake_minutes):
        return f"it woke at {laptop.wake_at} for the morning's work"

    last = last_timed_pull(runtime, now)
    if last is None:
        return None  # A day without games.
    until = last + timedelta(minutes=laptop.awake_after_last_pull_minutes)
    if now < until:
        return f"today has games, and the last timed pull runs out at {until.astimezone():%H:%M}"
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
