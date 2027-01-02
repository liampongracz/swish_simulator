"""The clock of a run that takes hours, such as a backfill or a watch. It lets a deploy go ahead.

A deploy holds the live copy and then waits two minutes for the live programs to end. A run that takes
hours would make it give up. Such a run waits before nearly every request, for the host's gap if for
nothing else, so its clock looks for the hold at every wait. It ends the run there, where nothing is half
done: what came back before is saved.
"""

from datetime import datetime

from swish.collectors.errors import CollectorError
from swish.common import Clock, Environment, Paths, held

# A longer wait is taken in parts of this length, and the hold is looked for before each.
_LOOK_EVERY_SECONDS = 15.0


class DeployWaitingError(CollectorError):
    """A deploy is waiting for this program to end."""

    def __init__(self) -> None:
        super().__init__("A deploy is waiting to move the live copy, so this run ended early.")


class DeployClock:
    """A clock whose waits end with DeployWaitingError once a deploy holds the live copy."""

    def __init__(self, paths: Paths, clock: Clock) -> None:
        self._paths = paths
        self._clock = clock

    def now(self) -> datetime:
        return self._clock.now()

    def sleep(self, seconds: float) -> None:
        while True:
            if held(self._paths):
                raise DeployWaitingError()
            if seconds <= 0:
                return
            part = min(seconds, _LOOK_EVERY_SECONDS)
            self._clock.sleep(part)
            seconds -= part


def ends_for_a_deploy(paths: Paths, clock: Clock) -> Clock:
    """The clock for a run that takes hours. No deploy waits for a program outside the live copy, so there
    it is the clock that was given."""
    return DeployClock(paths, clock) if paths.environment is Environment.LIVE else clock
