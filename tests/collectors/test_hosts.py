"""Every program calls a host one request at a time, at the host's pace, and leaves it alone when it fails."""

import random
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from swish.collectors import CollectorError, Host, HostState, HostStoppedError, host
from swish.common import Environment, HostSettings, Paths, WrongEnvironmentError
from swish.common.settings import load_settings
from tests.helpers import REPO_ROOT, FakeClock, repo_paths

STATS = HostSettings(
    min_gap_seconds=2.0,
    max_gap_seconds=3.0,
    timeout_seconds=30,
    retry_after_seconds=[30, 120, 600],
    stop_after_failures=3,
    stop_for_seconds=3600,
)
STEADY = STATS.model_copy(update={"min_gap_seconds": 2.5, "max_gap_seconds": 2.5})


def stats_host(paths: Paths, clock: FakeClock, rule: HostSettings = STEADY) -> Host:
    return Host(paths, "stats.nba.com", rule, clock, random.Random(7))


# Pace.


def test_the_first_request_goes_at_once_and_the_next_waits_out_the_gap(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    with stats.turn():
        pass
    assert clock.slept == []
    clock.advance(1.0)
    with stats.turn():
        pass
    assert clock.slept == [1.5]
    clock.advance(10.0)
    with stats.turn():
        pass
    assert clock.slept == [1.5]


def test_the_gap_runs_from_the_end_of_a_request(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    with stats.turn():
        clock.advance(20.0)  # A slow answer.
    with stats.turn():
        pass
    assert clock.slept == [2.5]


def test_the_gap_is_picked_at_random_inside_the_hosts_range(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock, STATS)
    for _ in range(30):
        with stats.turn():
            pass
    assert len(clock.slept) == 29
    assert all(2.0 <= wait <= 3.0 for wait in clock.slept)
    assert len(set(clock.slept)) > 20


def test_a_second_program_sees_the_first_ones_requests(home: Path) -> None:
    paths = repo_paths(home)
    clock = FakeClock()
    with stats_host(paths, clock).turn():
        pass
    clock.advance(0.5)
    another = stats_host(paths, clock)  # As another program would build it: the state is on disk.
    with another.turn():
        pass
    assert clock.slept == [2.0]


def test_each_host_has_its_own_pace(home: Path) -> None:
    paths = repo_paths(home)
    clock = FakeClock()
    with stats_host(paths, clock).turn():
        pass
    with Host(paths, "api.the-odds-api.com", STEADY, clock).turn():
        pass
    assert clock.slept == []


def test_a_clock_set_back_never_waits_longer_than_the_gap(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    with stats.turn():
        pass
    clock.time -= timedelta(hours=1)
    with stats.turn():
        pass
    assert clock.slept == [2.5]


# One at a time.


def test_two_programs_never_call_a_host_together(home: Path) -> None:
    paths = repo_paths(home)
    quick = STEADY.model_copy(update={"min_gap_seconds": 0.3, "max_gap_seconds": 0.3})
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from pathlib import Path\n"
            "from swish.collectors import Host\n"
            "from swish.common import Environment, HostSettings, Paths\n"
            "paths = Paths(Environment.TEST, Path(sys.argv[1]), Path(sys.argv[2]))\n"
            "rule = HostSettings.model_validate_json(sys.argv[3])\n"
            "with Host(paths, 'stats.nba.com', rule).turn():\n"
            "    print('in', flush=True)\n"
            "    time.sleep(0.4)\n",
            str(home),
            str(REPO_ROOT),
            quick.model_dump_json(),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "in"
    started = time.monotonic()
    with Host(paths, "stats.nba.com", quick).turn():
        waited = time.monotonic() - started
    holder.wait(timeout=10)
    assert holder.returncode == 0
    # It waited for the other program's request to end, and then for the gap after it.
    assert waited > 0.6


def test_a_turn_inside_a_turn_is_refused(home: Path) -> None:
    stats = stats_host(repo_paths(home), FakeClock())
    with stats.turn(), pytest.raises(CollectorError, match="already open"), stats.turn():
        pass
    with stats.turn():  # The host can be called again afterwards.
        pass


# Stopping after failures.


def test_three_failed_pulls_in_a_row_stop_the_host_for_an_hour(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    assert stats.failed() is None
    assert stats.failed() is None
    until = stats.failed()
    assert until == clock.now() + timedelta(hours=1)

    with (
        pytest.raises(HostStoppedError, match=r"stats\.nba\.com failed several pulls in a row") as stopped,
        stats.turn(),
    ):
        pass
    assert stopped.value.until == until
    assert clock.slept == []  # A stopped host is refused at once. Nothing waits an hour.

    clock.advance(3599)
    with pytest.raises(HostStoppedError), stats_host(repo_paths(home), clock).turn():
        pass
    clock.advance(2)
    with stats.turn():
        pass
    # After the stop the host gets its three tries again.
    assert stats.failed() is None


def test_a_pull_that_works_starts_the_count_again(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    stats.failed()
    stats.failed()
    stats.succeeded()
    assert stats.failed() is None
    assert stats.failed() is None
    assert stats.state().failures_in_a_row == 2


def test_a_failure_recorded_inside_a_turn_is_kept(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    stats.failed()
    stats.failed()
    with stats.turn():
        until = stats.failed()
    assert until is not None
    assert stats.state() == HostState(last_request_at=clock.now(), failures_in_a_row=0, stopped_until=until)


def test_a_host_with_no_stop_rule_is_never_stopped(home: Path) -> None:
    rule = STEADY.model_copy(update={"stop_after_failures": None})
    referees = Host(repo_paths(home), "official.nba.com", rule, FakeClock())
    assert [referees.failed() for _ in range(10)] == [None] * 10


# Retries.


def test_a_failed_pull_is_tried_again_after_each_wait_and_then_no_more(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    failed_at = clock.now()
    assert stats.retry_at(1, failed_at) == failed_at + timedelta(seconds=30)
    assert stats.retry_at(2, failed_at) == failed_at + timedelta(minutes=2)
    assert stats.retry_at(3, failed_at) == failed_at + timedelta(minutes=10)
    assert stats.retry_at(4, failed_at) is None
    no_retries = Host(
        repo_paths(home), "official.nba.com", STEADY.model_copy(update={"retry_after_seconds": []})
    )
    assert no_retries.retry_at(1, failed_at) is None


# The files behind it.


def test_a_damaged_state_file_counts_as_a_host_never_called(home: Path) -> None:
    paths = repo_paths(home)
    clock = FakeClock()
    stats = stats_host(paths, clock)
    with stats.turn():
        pass
    paths.host_state_file("stats.nba.com").write_text("{ half a fi")
    assert stats.state() == HostState()
    with stats.turn():
        pass
    assert stats.state().last_request_at == clock.now()


def test_dev_cannot_touch_the_live_host_state(home: Path) -> None:
    dev = repo_paths(home, Environment.DEV)
    live = repo_paths(home, Environment.LIVE)
    with Host(dev, "stats.nba.com", STEADY, FakeClock()).turn():
        pass
    assert dev.host_state_file("stats.nba.com").is_file()
    assert not live.host_state.exists()
    with pytest.raises(WrongEnvironmentError):
        dev.writable(live.host_lock_file("stats.nba.com"))


# The settings.


def test_every_host_in_the_settings_file_can_be_built(home: Path) -> None:
    paths = repo_paths(home)
    settings = load_settings(paths)
    assert set(settings.collectors.hosts) == {
        "stats.nba.com",
        "cdn.nba.com",
        "ak-static.cms.nba.com",
        "official.nba.com",
        "api.the-odds-api.com",
    }
    odds = host(paths, settings, "api.the-odds-api.com", FakeClock())
    assert odds.rule.retry_after_seconds == [5, 15, 30]
    # The Odds API is retried three times within a minute, because a timed snapshot can't wait.
    assert sum(odds.rule.retry_after_seconds) < 60


def test_a_host_with_no_rules_is_refused(home: Path) -> None:
    paths = repo_paths(home)
    with pytest.raises(CollectorError, match=r'has no \[hosts\."example\.com"\] table'):
        host(paths, load_settings(paths), "example.com")


def test_a_host_says_when_it_can_next_be_asked_without_waiting(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    assert stats.ready_at() is None

    with stats.turn():
        pass
    # The longest gap the host may ask for, so a caller that goes by this never has to wait.
    assert stats.ready_at() == clock.now() + timedelta(seconds=2.5)
    clock.advance(2.5)
    assert stats.ready_at() is None

    stats.failed(), stats.failed()
    until = stats.failed()
    assert until is not None and stats.ready_at() == until
    clock.advance(3601)
    assert stats.ready_at() is None


def test_another_program_can_call_the_host_while_one_waits_out_a_long_gap(home: Path) -> None:
    paths = repo_paths(home)
    clock = FakeClock()
    slow = stats_host(paths, clock, STEADY.model_copy(update={"min_gap_seconds": 60, "max_gap_seconds": 60}))
    quick = stats_host(paths, clock)
    with slow.turn():
        pass
    asked_at: list[datetime] = []
    sleep = clock.sleep

    def the_other_calls_meanwhile(seconds: float) -> None:
        sleep(seconds)
        if seconds > 50 and not asked_at:
            # The lock is free while this one waits. Held, this would never come back.
            with quick.turn():
                asked_at.append(clock.now())

    clock.sleep = the_other_calls_meanwhile  # type: ignore[method-assign]
    with slow.turn():
        # The gap runs from the other program's request as well.
        assert clock.now() == asked_at[0] + timedelta(seconds=60)


def test_a_host_that_works_again_is_no_longer_marked_as_stopped(home: Path) -> None:
    clock = FakeClock()
    stats = stats_host(repo_paths(home), clock)
    until = [stats.failed() for _ in range(3)][-1]
    assert until is not None
    clock.advance(3601)
    # A failure after the stop leaves the mark, since the host has kept failing.
    stats.failed()
    assert stats.state().stopped_until == until
    stats.succeeded()
    assert stats.state() == HostState()
    # Weeks later one request times out. Nothing says that the host was ever stopped.
    clock.advance(20 * 86400)
    stats.failed()
    assert stats.state() == HostState(failures_in_a_row=1)


def test_a_program_can_look_past_a_stop_it_made_while_the_others_keep_to_it(home: Path) -> None:
    clock, paths = FakeClock(), repo_paths(home)
    backfill = stats_host(paths, clock)
    for _ in range(3):
        until = backfill.failed()
    assert until == clock.now() + timedelta(hours=1)

    # Ten minutes later it asks again. A live lane still leaves the host alone for the whole hour.
    clock.advance(600)
    sooner = Host(paths, "stats.nba.com", STEADY, clock, random.Random(7), past=until)
    with sooner.turn():
        pass
    with pytest.raises(HostStoppedError), stats_host(paths, clock).turn():
        pass
    # One more failure doesn't let the others in either.
    sooner.failed()
    with pytest.raises(HostStoppedError), stats_host(paths, clock).turn():
        pass

    # A stop with another end holds for it as well.
    for _ in range(2):
        again = sooner.failed()
    assert again == clock.now() + timedelta(hours=1)
    with pytest.raises(HostStoppedError) as stopped, sooner.turn():
        pass
    assert stopped.value.until == again

    # Once the host works again for the one that asked, it works for everybody.
    sooner.succeeded()
    with stats_host(paths, clock).turn():
        pass


def test_the_state_file_is_never_seen_half_written(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock, paths = FakeClock(), repo_paths(home)
    stats = stats_host(paths, clock)
    until = [stats.failed() for _ in range(3)][-1]
    state, replaced = paths.host_state_file("stats.nba.com"), Path.replace

    def cut_off(staged: Path, target: Path) -> Path:
        # The power goes just before the new state takes the old one's place.
        raise OSError("no power")

    monkeypatch.setattr(Path, "replace", cut_off)
    with pytest.raises(OSError, match="no power"):
        stats.failed()
    monkeypatch.setattr(Path, "replace", replaced)
    assert HostState.from_json(state.read_text()).stopped_until == until
