"""Run by test_killed_save.py, as a program of its own: saves a file, killed at each step in turn.

For each number N from 1 up, a child process saves one file cleanly, then starts a second save and is
killed, with no chance to tidy up, just before the Nth call the writer makes to the operating system.
A write that is killed gets half its bytes onto the disk first. Each child has its own home folder,
``<base>/<N>``. The program ends at the first N the second save survives, and prints that N.
"""

import os
import sys
from pathlib import Path
from typing import Any

from swish.archive import Archive
from swish.common import Environment, Paths
from tests.archive.helpers import game_pull, json_reply

WATCHED = ("open", "write", "fsync", "close", "link", "unlink", "replace", "mkdir")
BIG = {"actions": [{"number": number, "text": "x" * 40} for number in range(2000)]}


def die_at(count: int) -> None:
    """From now on, count the calls the writer makes, and end this process at call ``count``."""
    made = 0

    def watched(name: str, real: Any) -> Any:
        def call(*arguments: Any, **named: Any) -> Any:
            nonlocal made
            made += 1
            if made == count:
                if name == "write":
                    handle, data = arguments
                    real(handle, bytes(data)[: len(data) // 2])
                os._exit(9)
            return real(*arguments, **named)

        return call

    for name in WATCHED:
        setattr(os, name, watched(name, getattr(os, name)))


def one_attempt(home: Path, count: int) -> None:
    paths = Paths(environment=Environment.TEST, home=home, checkout=Path(__file__).resolve().parents[2])
    paths.archive.mkdir(parents=True)
    archive = Archive(paths)
    archive.save(game_pull("playbyplayv3"), json_reply(BIG))
    die_at(count)
    archive.save(game_pull("boxscoretraditionalv3"), json_reply(BIG))


def main(base: Path) -> None:
    for count in range(1, 500):
        child = os.fork()
        if child == 0:
            one_attempt(base / str(count), count)
            os._exit(0)
        _, status = os.waitpid(child, 0)
        if os.waitstatus_to_exitcode(status) == 0:
            print(count)
            return
    raise SystemExit("The save never finished.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
