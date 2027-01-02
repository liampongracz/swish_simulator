"""A run that takes hours makes way for a deploy, which waits two minutes for the live programs to end."""

from datetime import timedelta
from pathlib import Path

import pytest

from swish.collectors.long_runs import DeployWaitingError, ends_for_a_deploy
from swish.common import Environment
from tests.helpers import FakeClock, make_paths, repo_paths


def test_a_long_wait_ends_within_seconds_of_a_deploy_holding_the_live_copy(home: Path) -> None:
    live = make_paths(home, Environment.LIVE)
    live.live_hold_file.parent.mkdir(parents=True, exist_ok=True)

    class Deployed(FakeClock):
        def sleep(self, seconds: float) -> None:
            super().sleep(seconds)
            if self.now() - began >= timedelta(minutes=5):
                live.live_hold_file.write_text("A deploy is moving the live copy.\n")

    time = Deployed()
    began = time.now()
    clock = ends_for_a_deploy(live, time)
    # A wait nobody interrupts is as long as it was to be.
    clock.sleep(40.0)
    assert clock.now() - began == timedelta(seconds=40) and sum(time.slept) == 40

    with pytest.raises(DeployWaitingError, match="A deploy is waiting to move the live copy"):
        clock.sleep(3600.0)
    assert timedelta(minutes=5) <= clock.now() - began <= timedelta(minutes=5, seconds=20)
    # With the hold in place no further wait begins, not even one of no length.
    asked = len(time.slept)
    with pytest.raises(DeployWaitingError):
        clock.sleep(0.0)
    assert len(time.slept) == asked


def test_outside_the_live_copy_no_deploy_ends_a_wait(home: Path) -> None:
    make_paths(home, Environment.LIVE).live_hold_file.parent.mkdir(parents=True, exist_ok=True)
    make_paths(home, Environment.LIVE).live_hold_file.write_text("A deploy is moving the live copy.\n")
    time = FakeClock()
    ends_for_a_deploy(repo_paths(home), time).sleep(3600.0)
    assert time.slept == [3600.0]
