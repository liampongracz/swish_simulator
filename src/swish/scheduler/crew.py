"""The crew: the processes that play the run queue's games.

What was chosen is in docs/decisions/2026-12-29-several-games-at-once.md.

A simulation is one core's work for half a minute, reads no file and never opens the database, so
several can be played at once while the job itself does everything that takes a turn at the database.
``Crew.play`` hands a game over and comes back at once. ``Crew.run_of`` gives the run once it has
been played.

- **A crew of one plays in the job's own process**, there and then. That is how the job worked before
  there was a crew, and how a test's stand-in for the simulator is played.
- **A larger crew starts its processes when it needs them**, one for each game that finds none free,
  so a minute with nothing to run starts none.
- **A run is the same whoever plays it.** The simulator's random numbers come from the game's own
  seed, and nothing is shared between processes.
- **A process that is stopped from outside**, as when the laptop runs out of memory, takes the whole
  crew's games with it. Each is played once more by a new crew before its run fails.
- **The processes never outlive the job.** A lane at its time limit ends without a word to them, so
  each watches for that itself. A job that breaks stops them before it lets go of the queue, so the next
  minute's job never plays its games beside those of the last.
"""

import logging
import os
import threading
from collections.abc import Callable, Collection
from concurrent.futures import FIRST_COMPLETED, CancelledError, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from multiprocessing import connection, get_context, parent_process
from types import TracebackType
from typing import Self

from swish.common import Clock, SimulatorSettings
from swish.features import Context
from swish.simulator import LeagueRates, Run, RunSettings

log = logging.getLogger(__name__)

Simulator = Callable[..., Run]


@dataclass(frozen=True)
class Task:
    """A game to play, with everything the simulator is given."""

    context: Context
    how: RunSettings
    config: SimulatorSettings
    league: LeagueRates | None
    code_commit: str | None
    clock: Clock


@dataclass(eq=False)
class Playing:
    """A game in the crew's hands."""

    task: Task
    run: Future[Run]
    # The processes it was handed to. None where the job played it itself.
    pool: ProcessPoolExecutor | None = field(default=None, repr=False)
    # It was lost with its process once, and is being played again.
    again: bool = False

    @property
    def done(self) -> bool:
        return self.run.done()


def _play(simulator: Simulator, task: Task) -> Run:
    return simulator(
        task.context,
        task.how,
        task.config,
        league=task.league,
        code_commit=task.code_commit,
        clock=task.clock,
    )


def _end_with_the_job() -> None:
    """Have this process end when the job's does, however that ends. A process that waits for its next
    game would never notice."""
    job = parent_process()
    if job is None:
        return
    sentinel = job.sentinel

    def watch() -> None:
        connection.wait([sentinel])
        os._exit(1)

    threading.Thread(target=watch, name="end-with-the-job", daemon=True).start()


class Crew:
    """``size`` games at a time, played by ``simulator``. Used as a block, at whose end the
    processes are let go."""

    def __init__(self, size: int, simulator: Simulator) -> None:
        self.size = size
        self._simulator = simulator
        self._pool: ProcessPoolExecutor | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        if kind is not None:
            # The games under way are nobody's any more. Left alone, each would be played to its end with the
            # program waiting for it, after the lane and the queue had been let go.
            for process in list((pool._processes or {}).values()):
                process.terminate()
        pool.shutdown(wait=kind is not None, cancel_futures=True)

    def play(self, task: Task) -> Playing:
        """Hand a game over to be played. If a new crew can't take it either, the job plays it itself,
        there and then: a run that is slow to come is better than none."""
        if self.size == 1:
            return Playing(task, self._by_the_job(task))
        for _ in range(2):
            try:
                return self._hand_over(task)
            except (BrokenProcessPool, OSError) as error:
                # It broke while nobody was looking, or the system wouldn't start another process. The
                # game was never begun, so this isn't its second go.
                log.warning("A game couldn't be handed to the crew: %s", error)
                self._let_go(self._pool)
        return Playing(task, self._by_the_job(task))

    def _hand_over(self, task: Task) -> Playing:
        if self._pool is None:
            # Started afresh and not copied from the job, which may have had the database open.
            self._pool = ProcessPoolExecutor(
                self.size, mp_context=get_context("spawn"), initializer=_end_with_the_job
            )
        return Playing(task, self._pool.submit(_play, self._simulator, task), self._pool)

    def _by_the_job(self, task: Task) -> Future[Run]:
        played: Future[Run] = Future()
        try:
            played.set_result(_play(self._simulator, task))
        except Exception as error:
            played.set_exception(error)
        return played

    def _let_go(self, pool: ProcessPoolExecutor | None) -> None:
        """Drop a crew that broke, so that the next game starts a new one."""
        if pool is not None and self._pool is pool:
            pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def run_of(self, one: Playing) -> Run | None:
        """The run of a game that has been played. None where it was lost with its process and is being
        played again, in the same ``Playing``.

        Raises what the simulator raised, and what became of its process for a game lost twice."""
        try:
            return one.run.result()
        except (BrokenProcessPool, CancelledError):
            # Cancelled is a game that was still waiting to begin when its crew was let go.
            self._let_go(one.pool)
            if one.again:
                raise
            log.warning("The process that played a game was stopped. It is played once more.")
            second = self.play(one.task)
            one.run, one.pool, one.again = second.run, second.pool, True
            return None

    def wait(self, playing: Collection[Playing], seconds: float) -> None:
        """Wait until one of these games has been played, and for ``seconds`` at most."""
        wait([one.run for one in playing], timeout=seconds, return_when=FIRST_COMPLETED)
