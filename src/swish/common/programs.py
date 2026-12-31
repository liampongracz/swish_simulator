"""Which live programs are running, and the hold that keeps new ones from starting.

The deploy command moves the live copy to a new commit, and it must not do that under a program that
is part way through its work. Two small things let it wait its turn:

- **Each live program announces itself.** It writes one file in ``state/running`` and keeps that file
  locked until it ends, however it ends. A file nobody holds locked is left over from a program that
  has gone.
- **The hold.** While the hold file exists beside the live copy, no live program starts. The deploy
  command makes it, waits for the programs that are running to end, moves the live copy and removes it.

Only live programs announce themselves, because nothing waits for a program in dev.
"""

import fcntl
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from swish.common.clock import Clock, SystemClock
from swish.common.environment import Environment
from swish.common.errors import StartupError
from swish.common.paths import Paths

# The deploy command sets this for the live commands it runs itself, which must start during the hold.
DEPLOY_VARIABLE = "SWISH_DEPLOYING"

# A file this new may belong to a program that has made it and not yet locked it.
_SETTLED_AFTER_SECONDS = 60.0

# How often, and how long apart, a locked file is read again when it doesn't say whose it is. Its program
# writes it in the moment after it has locked it.
_READS = 5
_READ_AGAIN_AFTER_SECONDS = 0.05

# The file this program holds locked. It is never closed, so the lock lasts until the program ends.
_announced: dict[Path, IO[str]] = {}


@dataclass(frozen=True)
class Program:
    """One running program, as it announced itself."""

    pid: int
    command: str
    started_at: datetime


def is_running(pid: int) -> bool:
    """Whether a program with this process ID is running on this computer, whoever started it."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _try_lock(handle: IO[str], kind: int) -> bool:
    try:
        fcntl.flock(handle, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _still_there(handle: IO[str], file: Path) -> bool:
    """Whether the open file is still the one under its name, and not one that has been replaced."""
    try:
        return os.fstat(handle.fileno()).st_ino == file.stat().st_ino
    except FileNotFoundError:
        return False


def _clear_left_over(folder: Path, now: datetime) -> None:
    """Remove the files of programs that have gone. A dead program's lock ended with it.

    Another program may clear up at the same time, and a new one with the same process ID may then have
    made its own file under the name. That file is a different one and isn't touched.
    """
    for file in folder.glob("*.json"):
        try:
            with file.open("r") as handle:
                age = now.timestamp() - os.fstat(handle.fileno()).st_mtime
                settled = age > _SETTLED_AFTER_SECONDS
                if settled and _try_lock(handle, fcntl.LOCK_EX) and _still_there(handle, file):
                    file.unlink(missing_ok=True)
        except OSError:
            continue


def _open_locked(file: Path) -> IO[str]:
    """Open and lock this program's own file.

    A file left by an earlier program with the same process ID may be removed by another program as it
    clears up, between the open and the lock. The lock is then on a file that is gone, so look again.
    """
    while True:
        handle = file.open("a")
        fcntl.flock(handle, fcntl.LOCK_EX)
        if _still_there(handle, file):
            return handle
        handle.close()


def announce(paths: Paths, now: datetime, command: str | None = None) -> None:
    """Record that this live program is running, until it ends. Does nothing in dev and test.

    It also does nothing before the state folder exists, which `swish doctor` creates: a home folder
    that new has nothing running in it.
    """
    if paths.environment is not Environment.LIVE or not paths.state.is_dir():
        return
    folder = paths.writable(paths.running)
    file = folder / f"{os.getpid()}.json"
    if file in _announced:
        return
    folder.mkdir(exist_ok=True)
    _clear_left_over(folder, now)
    handle = _open_locked(file)
    handle.truncate(0)
    json.dump(
        {
            "pid": os.getpid(),
            "command": command if command is not None else " ".join(["swish", *sys.argv[1:]]),
            "started_at": now.isoformat(),
        },
        handle,
    )
    handle.flush()
    _announced[file] = handle


def _as_announced(text: str) -> Program | None:
    """The program a file describes, or None if it doesn't hold a whole announcement."""
    try:
        record = json.loads(text)
        program = Program(
            pid=int(record["pid"]),
            command=str(record["command"]),
            started_at=datetime.fromisoformat(record["started_at"]),
        )
    except (ValueError, KeyError, TypeError):
        return None
    return program if program.started_at.tzinfo is not None else None


def _holder(file: Path, clock: Clock) -> Program | None:
    """The program that holds this file locked, or None if no program does.

    The lock alone proves that a program is running. So a file that doesn't say whose it is, even when
    it is read again, still counts: the deploy has to wait for that program like for any other.
    """
    for attempt in range(_READS):
        if attempt:
            clock.sleep(_READ_AGAIN_AFTER_SECONDS)
        try:
            with file.open("r") as handle:
                if _try_lock(handle, fcntl.LOCK_SH):
                    return None  # Nobody holds it, so its program has gone.
                made_at = os.fstat(handle.fileno()).st_mtime
                program = _as_announced(handle.read())
        except FileNotFoundError:
            return None  # Removed as we looked.
        if program is not None:
            return program
    pid = int(file.stem) if file.stem.isdecimal() else 0
    return Program(
        pid, f"a program that hasn't said what it is in {file.name}", datetime.fromtimestamp(made_at, UTC)
    )


def running(paths: Paths, clock: Clock | None = None) -> list[Program]:
    """The programs running in this environment, oldest first. This program itself is left out.

    It only reads, so the deploy command can ask about the live environment from outside it.
    """
    programs: list[Program] = []
    if not paths.running.is_dir():
        return programs
    for file in paths.running.glob("*.json"):
        program = _holder(file, clock or SystemClock())
        if program is not None and program.pid != os.getpid():
            programs.append(program)
    return sorted(programs, key=lambda program: program.started_at)


def held(paths: Paths, environ: Mapping[str, str] | None = None) -> bool:
    """True if this is a live program and the live copy is being held.

    A program that works for a long time asks between its pieces of work, and stops when it is.
    """
    environ = os.environ if environ is None else environ
    if paths.environment is not Environment.LIVE or environ.get(DEPLOY_VARIABLE) == "1":
        return False
    return paths.live_hold_file.exists()


def check_hold(paths: Paths, environ: Mapping[str, str] | None = None) -> None:
    """Raise StartupError if this is a live program and the live copy is being held."""
    environ = os.environ if environ is None else environ
    if paths.environment is not Environment.LIVE or environ.get(DEPLOY_VARIABLE) == "1":
        return
    try:
        note = paths.live_hold_file.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return
    except OSError:
        note = ""
    raise StartupError(
        f"Nothing starts from the live copy for now: {paths.live_hold_file} exists. "
        f"{note or 'A deploy is moving the live copy to a new commit.'} "
        "If no deploy is running, one stopped part way. Run `uv run swish deploy` again from the "
        "working clone, which finishes the move and removes the file."
    )
