"""A live program announces itself while it runs, and none starts while the live copy is held."""

import fcntl
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import pytest

from swish.common import DEPLOY_VARIABLE, Environment, Paths, StartupError, running, start
from swish.common import programs as programs_module
from swish.common.checkout import read_checkout
from swish.common.guard import check_start
from swish.common.paths import LIVE_COPY
from swish.common.programs import announce, check_hold
from tests.helpers import FakeClock, copy_component_settings, git, make_paths

NOW = datetime(2026, 11, 19, 23, 5, tzinfo=UTC)

# A stand-in for a live program: it announces itself, says so, and works until it is told to stop.
_PROGRAM = """
import sys
from datetime import UTC, datetime
from pathlib import Path
from swish.common import Environment, Paths
from swish.common.programs import announce

home = Path(sys.argv[1])
paths = Paths(environment=Environment.LIVE, home=home, checkout=home / "swish_sim_live")
announce(paths, datetime(2026, 11, 19, 23, 0, tzinfo=UTC), "swish collect daily")
print("announced", flush=True)
sys.stdin.read()
"""


def live(home: Path) -> Paths:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    paths.state.mkdir(parents=True, exist_ok=True)
    return paths


def start_program(home: Path) -> "subprocess.Popen[str]":
    program = subprocess.Popen(
        [sys.executable, "-c", _PROGRAM, str(home)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert program.stdout is not None
    assert program.stdout.readline().strip() == "announced"
    return program


@pytest.fixture(autouse=True)
def _forget_announcements(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(programs_module, "_announced", {})


def test_a_running_live_program_is_listed_until_it_ends(home: Path) -> None:
    paths = live(home)
    assert running(paths) == []
    program = start_program(home)
    try:
        [found] = running(paths)
        assert found.pid == program.pid
        assert found.command == "swish collect daily"
        assert found.started_at == datetime(2026, 11, 19, 23, 0, tzinfo=UTC)
    finally:
        program.communicate("")
    assert running(paths) == []


def test_a_program_that_hands_over_to_another_is_no_longer_listed(home: Path) -> None:
    """``swish ui`` starts as every live command does and then becomes Streamlit, in the same process.
    The lock on its file ends there, so an app left running doesn't hold up a deploy."""
    paths = live(home)
    after = "import sys; print('handed over', flush=True); sys.stdin.read()"
    code = _PROGRAM.replace(
        "sys.stdin.read()", f"import os; os.execv(sys.executable, [sys.executable, '-c', {after!r}])"
    )
    program = subprocess.Popen(
        [sys.executable, "-c", code, str(home)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert program.stdout is not None
        assert [program.stdout.readline().strip() for _ in range(2)] == ["announced", "handed over"]
        assert program.poll() is None and running(paths) == []
    finally:
        program.communicate("")


def test_a_program_that_is_killed_is_no_longer_listed(home: Path) -> None:
    paths = live(home)
    program = start_program(home)
    program.kill()
    program.wait()
    assert running(paths) == []
    # Its file stays until the next live program starts, which clears it once it has settled.
    assert [file.name for file in paths.running.iterdir()] == [f"{program.pid}.json"]
    old = time.time() - 3600
    os.utime(paths.running / f"{program.pid}.json", (old, old))
    announce(paths, datetime.now(UTC))
    assert [file.name for file in paths.running.iterdir()] == [f"{os.getpid()}.json"]


def test_clearing_up_never_removes_the_file_of_a_new_program_with_the_same_process_id(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program clears the old file and a new one makes its own, just as this one has looked."""
    paths = live(home)
    paths.running.mkdir()
    file = paths.running / "4321.json"
    file.write_text("{}")
    old = time.time() - 3600
    os.utime(file, (old, old))
    held_by_the_new_one: list[IO[str]] = []
    try_lock = programs_module._try_lock

    def lock_after_the_file_was_replaced(handle: IO[str], kind: int) -> bool:
        if not held_by_the_new_one:
            # The old file is kept under another name, so that its inode can't be used again.
            file.rename(paths.running / "4321.old")
            held_by_the_new_one.append(file.open("w"))
            fcntl.flock(held_by_the_new_one[0], fcntl.LOCK_EX)
        return try_lock(handle, kind)

    monkeypatch.setattr(programs_module, "_try_lock", lock_after_the_file_was_replaced)

    announce(paths, datetime.now(UTC))

    assert held_by_the_new_one and file.exists()


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"pid": 4321, "comm',
        "[1, 2]",
        '{"pid": null, "command": "swish lane run", "started_at": null}',
        '{"pid": 4321, "command": "swish lane run", "started_at": "2026-11-19T23:00:00"}',
    ],
)
def test_a_locked_file_counts_as_a_running_program_whatever_it_says(home: Path, text: str) -> None:
    paths, clock = live(home), FakeClock()
    paths.running.mkdir()
    file = paths.running / "4321.json"
    file.write_text(text)
    program = start_program(home)
    try:
        with file.open("r") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            found = {each.pid: each.command for each in running(paths, clock)}
        assert found == {
            4321: "a program that hasn't said what it is in 4321.json",
            program.pid: "swish collect daily",
        }
        assert len(clock.slept) == 4
        assert [each.pid for each in running(paths, clock)] == [program.pid]
    finally:
        program.communicate("")


def test_a_program_caught_as_it_writes_its_file_is_read_a_moment_later(home: Path) -> None:
    paths = live(home)
    paths.running.mkdir()
    file = paths.running / "4321.json"
    record = '{"pid": 4321, "command": "swish lane run", "started_at": "2026-11-19T23:00:00+00:00"}'

    class Writes(FakeClock):
        def sleep(self, seconds: float) -> None:
            super().sleep(seconds)
            file.write_text(record)

    with file.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        [found] = running(paths, Writes())

    assert (found.pid, found.command) == (4321, "swish lane run")


def test_the_list_can_be_read_from_another_environment(home: Path) -> None:
    live(home)
    program = start_program(home)
    try:
        dev = make_paths(home, Environment.DEV)
        assert [found.pid for found in running(dev.for_reading(Environment.LIVE))] == [program.pid]
    finally:
        program.communicate("")


def test_a_program_does_not_list_itself(home: Path) -> None:
    paths = live(home)
    announce(paths, NOW, "swish deploy")
    assert (paths.running / f"{os.getpid()}.json").is_file()
    assert running(paths) == []


def test_dev_and_test_programs_do_not_announce_themselves(home: Path) -> None:
    for environment in (Environment.DEV, Environment.TEST):
        paths = make_paths(home, environment)
        paths.state.mkdir(parents=True)
        announce(paths, NOW)
        assert not paths.running.exists()


def test_nothing_is_announced_before_the_data_folders_exist(home: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    announce(paths, NOW)
    assert not paths.data.exists()


# The hold.


def test_a_live_program_does_not_start_while_the_live_copy_is_held(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    check_start(paths, read_checkout(paths), {})
    paths.live_hold_file.write_text("`swish deploy` is moving the live copy to commit abc1234.\n")
    with pytest.raises(StartupError, match="Nothing starts from the live copy for now") as stopped:
        check_start(paths, read_checkout(paths), {})
    assert "moving the live copy to commit abc1234" in str(stopped.value)
    paths.live_hold_file.unlink()
    check_start(paths, read_checkout(paths), {})


def test_the_hold_is_reported_before_a_half_moved_checkout(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    paths.live_hold_file.write_text("A deploy is under way.\n")
    (live_copy / "half_written.py").write_text("x = 1\n")
    with pytest.raises(StartupError, match="Nothing starts from the live copy for now"):
        check_start(paths, read_checkout(paths), {})


def test_the_deploys_own_live_commands_start_during_the_hold(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    paths.live_hold_file.write_text("A deploy is under way.\n")
    check_start(paths, read_checkout(paths), {DEPLOY_VARIABLE: "1"})


def test_the_hold_only_stops_live_programs(home: Path) -> None:
    home.mkdir()
    make_paths(home, Environment.DEV).live_hold_file.write_text("A deploy is under way.\n")
    for environment in (Environment.DEV, Environment.TEST):
        check_hold(make_paths(home, environment), {})


def test_start_announces_a_live_program_and_looks_at_the_hold_again(
    home: Path, live_copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = live(home)
    copy_component_settings(paths)
    git(live_copy, "add", "-A")
    git(live_copy, "commit", "--quiet", "-m", "settings")
    git(live_copy, "push", "--quiet", "origin", "HEAD:main")
    monkeypatch.setattr("swish.common.runtime.find_checkout", lambda: live_copy, raising=False)
    monkeypatch.setattr("swish.common.paths.find_checkout", lambda: live_copy)
    environ = {"SWISH_ENV": "live", "SWISH_HOME": str(home)}

    # The UI is left running for days, so it says nothing: a deploy would wait for it for ever.
    assert start(environ, announces=False).environment is Environment.LIVE
    assert not paths.running.exists()

    start(environ)
    assert (paths.running / f"{os.getpid()}.json").is_file()

    # A deploy that begins just after the guard has looked is still seen.
    def hold_begins(*_: object) -> None:
        paths.live_hold_file.write_text("A deploy is under way.\n")

    monkeypatch.setattr("swish.common.runtime.announce", hold_begins)
    with pytest.raises(StartupError, match="Nothing starts from the live copy for now"):
        start(environ)
