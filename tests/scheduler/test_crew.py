"""The crew that plays the run queue's games: several at once, each in a process of its own."""

import os
import subprocess
import sys
import time
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.common import SystemClock
from swish.common.settings import load_settings
from swish.scheduler.crew import Crew, Playing, Task
from swish.simulator import RunSettings, simulate
from swish.simulator.errors import SimulatorError
from swish.simulator.rates import stand_in
from swish.simulator.record import ANCHOR, RECONCILIATION
from tests.helpers import REPO_ROOT, repo_paths
from tests.scheduler.crew_helpers import LONG, Game, is_stopped, refuses, sleeps, task, who_played
from tests.simulator.helpers import STAGE_3_VALUES, stage_2_context


def played(crew: Crew, one: Playing) -> Any:
    """The run of a game, however often it has to be played."""
    until = time.monotonic() + LONG
    while time.monotonic() < until:
        crew.wait([one], 1.0)
        if one.done and (run := crew.run_of(one)) is not None:
            return run
    raise AssertionError("The game never ended.")


def test_a_crew_of_one_plays_in_the_jobs_own_process(tmp_path: Path) -> None:
    with Crew(1, who_played) as crew:
        one = crew.play(task(Game("a", tmp_path)))
        assert one.done and crew.run_of(one) == os.getpid()  # type: ignore[comparison-overlap]
    with Crew(1, refuses) as crew, pytest.raises(SimulatorError, match="Game a has no rotation"):
        crew.run_of(crew.play(task(Game("a", tmp_path))))


def test_a_larger_crew_plays_its_games_at_once_in_processes_of_their_own(tmp_path: Path) -> None:
    # Each game ends only once the other has begun, so one after the other they would never end.
    with Crew(2, who_played) as crew:
        both = [
            crew.play(task(Game("a", tmp_path, others=("b",)))),
            crew.play(task(Game("b", tmp_path, others=("a",)))),
        ]
        processes = {played(crew, one) for one in both}
    assert len(processes) == 2 and os.getpid() not in processes


def test_what_the_simulator_refuses_is_said_by_the_job(tmp_path: Path) -> None:
    with Crew(2, refuses) as crew, pytest.raises(SimulatorError, match="Game a has no rotation"):
        played(crew, crew.play(task(Game("a", tmp_path))))


def test_a_game_lost_with_its_process_is_played_once_more(tmp_path: Path) -> None:
    with Crew(2, is_stopped) as crew:
        one = crew.play(task(Game("a", tmp_path)))
        assert played(crew, one) != os.getpid() and one.again
        # A game lost twice is lost, and the crew plays on.
        lost = crew.play(task(Game("always", tmp_path)))
        with pytest.raises(BrokenProcessPool):
            played(crew, lost)
        assert played(crew, crew.play(task(Game("a", tmp_path))))


@pytest.mark.parametrize("error", [BrokenProcessPool("It is broken."), OSError("No more processes.")])
def test_the_job_plays_a_game_itself_when_no_crew_will_take_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    asked = []

    def submit(pool: ProcessPoolExecutor, *what: Any) -> Any:
        asked.append(pool)
        raise error

    monkeypatch.setattr(ProcessPoolExecutor, "submit", submit)
    with Crew(2, who_played) as crew:
        assert played(crew, crew.play(task(Game("a", tmp_path)))) == os.getpid()
    # Two crews were tried, the second a new one.
    assert len({id(pool) for pool in asked}) == len(asked) == 2


def test_a_game_that_was_waiting_when_its_crew_was_let_go_is_played_by_the_next(tmp_path: Path) -> None:
    with Crew(2, who_played) as crew:
        one = crew.play(task(Game("a", tmp_path)))
        waiting: Future[Any] = Future()
        waiting.cancel()
        waiting.set_running_or_notify_cancel()
        one.run = waiting
        assert played(crew, one) != os.getpid() and one.again


# A job that hands a game to its crew, says which process plays it and ends as a lane at its time
# limit does: at once, without a word to anyone.
JOB = """
import os, sys, time
from pathlib import Path
from tests.scheduler.crew_helpers import Game, sleeps, task
from swish.scheduler.crew import Crew

if __name__ == "__main__":
    folder = Path(sys.argv[1])
    Crew(2, sleeps).play(task(Game("a", folder)))
    while not (folder / "a").exists() or not (folder / "a").read_text():
        time.sleep(0.01)
    os._exit(124)
"""


def test_no_process_outlives_a_job_that_is_stopped(tmp_path: Path) -> None:
    job = tmp_path / "job.py"
    job.write_text(JOB, encoding="utf-8")
    # This checkout's code first, which in a git worktree isn't the code that is installed.
    folders = [str(REPO_ROOT / "src"), str(REPO_ROOT), *filter(None, [os.environ.get("PYTHONPATH")])]
    environ = {**os.environ, "PYTHONPATH": os.pathsep.join(folders)}
    ended = subprocess.run([sys.executable, str(job), str(tmp_path)], env=environ, check=False, timeout=LONG)
    assert ended.returncode == 124
    process = int((tmp_path / "a").read_text(encoding="utf-8"))
    until = time.monotonic() + LONG / 4
    while _is_running(process):
        assert time.monotonic() < until, "The process that played the game is still there."
        time.sleep(0.05)


def test_a_job_that_breaks_leaves_no_game_being_played(tmp_path: Path) -> None:
    """The lane and the queue are let go next, and the next minute's job starts a crew of its own."""
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="The database is gone"), Crew(2, sleeps) as crew:
        for name in ("a", "b"):
            crew.play(task(Game(name, tmp_path)))
        while not all((tmp_path / name).exists() and (tmp_path / name).read_text() for name in ("a", "b")):
            assert time.monotonic() - began < LONG / 2, "The games never began."
            time.sleep(0.01)
        raise RuntimeError("The database is gone.")
    # Neither game was waited for, and neither process is left to play on.
    assert time.monotonic() - began < LONG
    assert not [name for name in ("a", "b") if _is_running(int((tmp_path / name).read_text()))]


def _is_running(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    # One that has ended and that nobody has asked after is still listed, on Linux as a zombie.
    status = Path(f"/proc/{process}/status")
    try:
        return "State:\tZ" not in status.read_text(encoding="utf-8")
    except OSError:
        return not Path("/proc").exists()


def test_a_run_is_the_same_whoever_plays_it(home: Path) -> None:
    config = load_settings(repo_paths(home)).simulator.model_copy(update={"block_size": 40, "sims": 80})
    context = replace(stage_2_context(*STAGE_3_VALUES), stage=3)
    # Without the pilots, which would take most of the test's time.
    how = RunSettings(stage=3, layers_off=(ANCHOR, RECONCILIATION))
    whole = Task(context, how, config.at_stage(3), stand_in(), None, SystemClock())
    with Crew(1, simulate) as alone, Crew(2, simulate) as several:
        here, there = played(alone, alone.play(whole)), played(several, several.play(whole))
    assert here.record.checks == there.record.checks and here.record.seed == there.record.seed
    for name, array in vars(here.simulations).items():
        if isinstance(array, np.ndarray):
            assert np.array_equal(array, getattr(there.simulations, name)), name
