"""The Mac's own tools, as the probe uses them: crontab, pmset, ioreg and caffeinate.

Every call goes through ``run``, which a test replaces. Tools are named by their full path because cron
gives a job a short PATH.
"""

import re
import subprocess
from datetime import datetime

CRONTAB = "/usr/bin/crontab"
PMSET = "/usr/bin/pmset"
IOREG = "/usr/sbin/ioreg"
CAFFEINATE = "/usr/bin/caffeinate"
SUDO = "/usr/bin/sudo"

BLOCK_BEGIN = "# swish J1 probe: begin. Remove with: uv run python -m scripts.probe_j1 remove"
BLOCK_END = "# swish J1 probe: end"

_LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4})\s+(Sleep|Wake|DarkWake)\s+(.*)$")
_CLAMSHELL = re.compile(r'"AppleClamshellState"\s*=\s*(Yes|No)')
_SOURCE = re.compile(r"Now drawing from '([^']+)'")


def run(arguments: list[str], stdin: str | None = None, timeout: float = 60) -> tuple[int, str]:
    """Run a tool and return its exit code and what it printed."""
    try:
        done = subprocess.run(
            arguments, input=stdin, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    return done.returncode, done.stdout + done.stderr


def run_as_root(arguments: list[str]) -> int:
    """Run a tool with sudo, at the terminal, so that sudo can ask for the password."""
    try:
        return subprocess.run([SUDO, *arguments], check=False).returncode
    except OSError:
        return 1


def power() -> str | None:
    """ "power" on the charger, "battery" off it, or None when pmset doesn't say."""
    code, output = run([PMSET, "-g", "batt"])
    found = _SOURCE.search(output) if code == 0 else None
    if found is None:
        return None
    return "power" if found.group(1) == "AC Power" else "battery"


def lid() -> str | None:
    """ "open" or "closed", or None on a Mac without a lid."""
    code, output = run([IOREG, "-r", "-k", "AppleClamshellState", "-d", "4"])
    found = _CLAMSHELL.search(output) if code == 0 else None
    if found is None:
        return None
    return "closed" if found.group(1) == "Yes" else "open"


def keep_awake(seconds: int) -> bool:
    """Start caffeinate on its own, so that it outlives this program. Returns whether it started."""
    try:
        subprocess.Popen(
            [CAFFEINATE, "-i", "-s", "-t", str(seconds)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def power_settings() -> str:
    """The power settings in force, as pmset prints them."""
    return run([PMSET, "-g"])[1].strip()


def wake_schedule() -> str:
    """The wakes that are scheduled, as pmset prints them."""
    return run([PMSET, "-g", "sched"])[1].strip()


def schedule_wake(when: datetime) -> bool:
    """Schedule one wake, at a local time. Needs the password."""
    stamp = when.astimezone().strftime("%m/%d/%y %H:%M:%S")
    return run_as_root([PMSET, "schedule", "wake", stamp]) == 0


def repeat_wake(clock_time: str) -> bool:
    """Set the one repeating wake, every day at a local time such as 05:55. Needs the password."""
    return run_as_root([PMSET, "repeat", "wakeorpoweron", "MTWRFSU", f"{clock_time}:00"]) == 0


def cancel_repeat_wake() -> bool:
    return run_as_root([PMSET, "repeat", "cancel"]) == 0


def sleep_now() -> bool:
    return run([PMSET, "sleepnow"])[0] == 0


def sleep_log(since: datetime, until: datetime) -> list[str]:
    """What macOS logged about sleeping and waking between two times, one line for each event."""
    code, output = run([PMSET, "-g", "log"], timeout=120)
    if code != 0:
        return []
    lines: list[str] = []
    for line in output.splitlines():
        found = _LOG_LINE.match(line)
        if found is None:
            continue
        at = datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S %z")
        if since <= at <= until:
            lines.append(f"{at.astimezone():%H:%M:%S}  {found.group(2):<8}  {found.group(3).strip()[:140]}")
    return lines


# The crontab.


def cron_lines(checkout: str, log_file: str, lanes: tuple[str, ...]) -> list[str]:
    """The probe's block of crontab lines: one line a lane, every minute, as the scheduler will have."""
    lines = [BLOCK_BEGIN]
    lines.extend(
        f'* * * * * cd "{checkout}" && .venv/bin/python -m scripts.probe_j1 tick {lane} >> "{log_file}" 2>&1'
        for lane in lanes
    )
    lines.append(BLOCK_END)
    return lines


def without_block(crontab: str) -> str:
    """A crontab with the probe's block taken out, and everything else as it was."""
    kept: list[str] = []
    inside = False
    for line in crontab.splitlines():
        if line.strip() == BLOCK_BEGIN:
            inside = True
        elif line.strip() == BLOCK_END:
            inside = False
        elif not inside:
            kept.append(line)
    return "\n".join(kept).strip("\n")


def read_crontab() -> str:
    """This user's crontab. Empty when there is none."""
    code, output = run([CRONTAB, "-l"])
    return output if code == 0 else ""


def write_crontab(text: str) -> bool:
    return run([CRONTAB, "-"], stdin=text.strip("\n") + "\n")[0] == 0
