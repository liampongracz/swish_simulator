"""Stand-ins for the simulator that a crew's processes can play. They are here and not with the tests,
since a process of its own finds what it is to run by the module's name."""

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from swish.common import SystemClock
from swish.scheduler.crew import Task
from swish.simulator import RunSettings
from swish.simulator.errors import SimulatorError

# Far longer than any of these takes, so that a game that never ends fails its test.
LONG = 60.0


@dataclass(frozen=True)
class Game:
    """What a stand-in for the simulator is told, in the place of a game's context."""

    name: str
    folder: Path
    others: tuple[str, ...] = ()


def task(game: Any) -> Task:
    return Task(game, RunSettings(stage=2), cast(Any, None), None, None, SystemClock())


def who_played(game: Game, how: RunSettings, config: Any, **more: Any) -> Any:
    """Hands back the process it ran in, once every other game it is told of has begun."""
    (game.folder / game.name).touch()
    until = time.monotonic() + LONG
    while not all((game.folder / other).exists() for other in game.others):
        assert time.monotonic() < until, "The other game never began."
        time.sleep(0.01)
    return os.getpid()


def refuses(game: Game, how: RunSettings, config: Any, **more: Any) -> Any:
    raise SimulatorError(f"Game {game.name} has no rotation.")


def is_stopped(game: Game, how: RunSettings, config: Any, **more: Any) -> Any:
    """Its process is gone in the middle of the game: the first time, or every time for "always"."""
    begun = game.folder / game.name
    if not begun.exists() or game.name == "always":
        begun.touch()
        os._exit(9)
    return os.getpid()


def sleeps(game: Game, how: RunSettings, config: Any, **more: Any) -> Any:
    (game.folder / game.name).write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(LONG)
