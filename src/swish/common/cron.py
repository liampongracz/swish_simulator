"""The crontab lines that start the four lanes, and the laptop's wake time.

Cron starts each lane every minute from the live copy, and the lanes decide what is due. So the crontab
holds four lines and no job times, and it never changes when a job is added.

This module only works out what the lines should be and whether a crontab has them. The scheduler's
``swish cron`` commands install them, and the doctor checks them.
"""

import re
import shlex
import shutil
import subprocess

from swish.common.environment import Environment
from swish.common.paths import Paths
from swish.common.settings import LANES

BEGIN = "# >>> swish lanes. Written by `swish cron install`. Change them with that command. >>>"
END = "# <<< swish lanes <<<"

# Cron gives a program almost no PATH. The lanes need git, and on a game day caffeinate.
CRON_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def cron_log(paths: Paths) -> str:
    """Where cron sends what the lanes print: a line for each run a lane wrote down."""
    return str(paths.for_reading(Environment.LIVE).logs / "cron.log")


def lane_line(paths: Paths, lane: str) -> str:
    """The crontab line that starts one lane from the live copy every minute.

    It looks for the deploy's hold file before it starts Python, so a held live copy isn't even asked
    to start.
    """
    swish = paths.live_copy / ".venv" / "bin" / "swish"
    return (
        f"* * * * * [ -e {shlex.quote(str(paths.live_hold_file))} ] || "
        f"PATH={CRON_PATH} SWISH_ENV=live SWISH_HOME={shlex.quote(str(paths.home))} "
        f"{shlex.quote(str(swish))} lane {lane} >> {shlex.quote(cron_log(paths))} 2>&1"
    )


def block(paths: Paths) -> str:
    """The lines swish keeps in the crontab, between two marks so they can be found again."""
    return "\n".join([BEGIN, *(lane_line(paths, lane) for lane in LANES), END])


def without_block(crontab: str) -> str:
    """A crontab with swish's lines taken out and everything else as it was."""
    kept: list[str] = []
    inside = False
    for line in crontab.splitlines():
        if line.strip() == BEGIN:
            inside = True
        elif line.strip() == END:
            inside = False
        elif not inside:
            kept.append(line)
    return "\n".join(kept).strip("\n")


def with_block(crontab: str, paths: Paths) -> str:
    """A crontab with swish's lines as they should be, after whatever else it holds."""
    rest = without_block(crontab)
    return (f"{rest}\n\n" if rest else "") + block(paths) + "\n"


def missing_lanes(crontab: str, paths: Paths) -> list[str]:
    """The lanes whose line the crontab lacks, or has in another form than this code would write."""
    lines = {line.strip() for line in crontab.splitlines()}
    return [lane for lane in LANES if lane_line(paths, lane) not in lines]


def read_crontab() -> str | None:
    """This user's crontab. Empty if there is none, and None on a computer without the crontab tool."""
    tool = shutil.which("crontab")
    if tool is None:
        return None
    done = subprocess.run([tool, "-l"], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else ""


def write_crontab(text: str) -> None:
    """Replace this user's crontab."""
    subprocess.run(["crontab", "-"], input=text, text=True, check=True)


def wake_command(wake_at: str) -> str:
    """The command that has the laptop wake at this time every day. It needs an administrator."""
    return f"sudo pmset repeat wakeorpoweron MTWRFSU {wake_at}:00"


def read_wake_schedule() -> str | None:
    """What macOS says about its scheduled wakes. None on a computer without the pmset tool."""
    tool = shutil.which("pmset")
    if tool is None:
        return None
    done = subprocess.run([tool, "-g", "sched"], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else ""


def wakes_at(schedule: str, wake_at: str) -> bool:
    """Whether a repeating wake at this time, every day, is in what ``pmset -g sched`` printed.

    The line looks like ``wakepoweron at 5:55AM every day``.
    """
    hour, minute = (int(part) for part in wake_at.split(":"))
    shown = f"{(hour - 1) % 12 + 1}:{minute:02d}{'AM' if hour < 12 else 'PM'}"
    repeating = schedule.split("Repeating power events:", 1)[-1] if "Repeating" in schedule else ""
    return any(
        re.search(rf"\bwake\w* at {re.escape(shown)}\b", line) and "every day" in line
        for line in repeating.splitlines()
    )
