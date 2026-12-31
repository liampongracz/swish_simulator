"""The deploy command moves the live copy only once the commit has passed, and says what state it left.

git is real here: each test has a bare repository standing in for GitHub and a live copy cloned from it.
uv, pytest and each copy's own swish are stood in for, and the test says how each one ends.
"""

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any

import pytest

from swish.common import DEPLOY_VARIABLE, Environment, Paths, Runtime, SwishError
from swish.common.checkout import read_checkout
from swish.common.guard import check_start
from swish.common.paths import LIVE_COPY
from swish.common.settings import load_settings
from swish.db import THREADS_VARIABLE, migrate
from swish.scheduler import deploy
from swish.scheduler.deploy import STAGE_VARIABLE, DeployError, Done, run_command
from tests.helpers import REPO_ROOT, FakeClock, git, make_paths


@dataclass(frozen=True)
class Call:
    """One command a deploy ran that isn't git."""

    name: str
    cwd: Path
    env: Mapping[str, str]
    arguments: tuple[str, ...]


@dataclass
class FakeShell:
    """Runs git for real. Records uv, pytest and swish, and ends each as the test asks."""

    ends: dict[str, Done] = field(default_factory=dict)
    during: dict[str, Callable[[Call], None]] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)

    def __call__(
        self,
        arguments: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        show: bool = False,
        timeout: float | None = None,
    ) -> Done:
        program = Path(arguments[0]).name
        if program == "git":
            return run_command(arguments, cwd=cwd, env=env, timeout=timeout)
        if program == "python":
            # The fast tests are the run that shares the cores between workers.
            name = "fast tests" if "-n" in arguments else "slow tests"
        elif program == "swish" and (env or {}).get("SWISH_ENV") == "live":
            name = f"live swish {' '.join(arguments[1:])}"
        elif program == "swish" and (env or {}).get("SWISH_ENV") == "test":
            name = f"rehearsal swish {' '.join(arguments[1:])}"
        else:
            name = " ".join([program, *arguments[1:3]]) if program == "uv" else f"swish {arguments[1]}"
            if program == "uv":
                name = f"{name} in the {'live copy' if cwd.name == LIVE_COPY else 'test copy'}"
        call = Call(name, cwd, dict(env or {}), tuple(arguments))
        self.calls.append(call)
        if name in self.during:
            self.during[name](call)
        return self.ends.get(name, Done(0))

    @property
    def names(self) -> list[str]:
        return [call.name for call in self.calls]


def head(folder: Path, name: str = "HEAD") -> str:
    done = run_command(["git", "-C", str(folder), "rev-parse", name], cwd=folder)
    assert done.ok, done.output
    return done.output


def tags(folder: Path) -> list[str]:
    return run_command(["git", "-C", str(folder), "tag"], cwd=folder).output.split()


def push_to_main(home: Path, origin: Path, name: str) -> str:
    """Commit a file in the working clone and push it to main, as a merged change would arrive."""
    clone = home / "swish_sim"
    if not clone.exists():
        git(home, "clone", "--quiet", str(origin), str(clone))
    git(clone, "pull", "--quiet", "origin", "main")
    (clone / name).write_text("x = 1\n")
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", f"add {name}")
    git(clone, "push", "--quiet", "origin", "HEAD:main")
    return head(clone)


def dev_runtime(home: Path, checkout: Path) -> Runtime:
    paths = Paths(environment=Environment.DEV, home=home, checkout=checkout)
    settings = load_settings(Paths(environment=Environment.TEST, home=home, checkout=REPO_ROOT))
    return Runtime(paths=paths, checkout=read_checkout(paths), settings=settings)


@pytest.fixture
def said() -> list[str]:
    return []


@pytest.fixture
def shell() -> FakeShell:
    return FakeShell()


@pytest.fixture
def staged(
    home: Path, origin: Path, live_copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Runtime, str]:
    """A new commit on main, fetched into the live copy, and a test copy of it as the start makes one."""
    target = push_to_main(home, origin, "feature.py")
    git(live_copy, "fetch", "--quiet", "origin")
    stage = tmp_path / "stage" / "swish_sim_test_copy"
    stage.parent.mkdir()
    git(tmp_path, "clone", "--quiet", "--no-checkout", str(live_copy), str(stage))
    git(stage, "checkout", "--quiet", "--detach", target)
    monkeypatch.setenv(STAGE_VARIABLE, str(stage))
    return dev_runtime(home, stage), target


def finish(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    *,
    check: bool = False,
    wait_seconds: int = 120,
) -> None:
    runtime, target = staged
    deploy.finish(
        runtime, FakeClock(), said.append, commit=target, check=check, wait_seconds=wait_seconds, shell=shell
    )


def live_paths(home: Path) -> Paths:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    paths.state.mkdir(parents=True, exist_ok=True)
    return paths


@pytest.fixture
def a_running_program(home: Path) -> Iterator[IO[str]]:
    """A live program that has announced itself and is still at work."""
    folder = live_paths(home).running
    folder.mkdir()
    handle = (folder / "4242.json").open("a")
    fcntl.flock(handle, fcntl.LOCK_EX)
    json.dump({"pid": 4242, "command": "swish lane bulk", "started_at": "2025-11-19T11:00:00+00:00"}, handle)
    handle.flush()
    yield handle
    handle.close()


# A command that has something to put right before it ends, as a deploy has its hold file, and a live
# command the database it was writing to. It takes longer over it than ``subprocess.run`` would wait.
ENDS_IN_ITS_OWN_WAY = """
import signal, sys, time
from pathlib import Path

signal.signal(signal.SIGINT, signal.default_int_handler)
folder = Path(sys.argv[1])
(folder / "began").touch()
try:
    time.sleep(60)
except KeyboardInterrupt:
    time.sleep(1.0)
    (folder / "let_go").touch()
"""
RUNS_IT = """
import signal, sys
from pathlib import Path
from swish.scheduler.deploy import run_command

signal.signal(signal.SIGINT, signal.default_int_handler)
folder = Path(sys.argv[1])
try:
    command = [sys.executable, str(folder / "command.py"), str(folder)]
    run_command(command, cwd=folder, show=sys.argv[2] == "show")
except KeyboardInterrupt:
    sys.exit(3 if (folder / "let_go").exists() else 4)
"""


@pytest.mark.parametrize("show", ["show", "keep"])
def test_ctrl_c_lets_the_command_that_is_running_end_in_its_own_way(tmp_path: Path, show: str) -> None:
    (tmp_path / "command.py").write_text(ENDS_IN_ITS_OWN_WAY)
    (tmp_path / "runs_it.py").write_text(RUNS_IT)
    folders = [str(REPO_ROOT / "src"), *filter(None, [os.environ.get("PYTHONPATH")])]
    program = subprocess.Popen(
        [sys.executable, str(tmp_path / "runs_it.py"), str(tmp_path), show],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(folders)},
        start_new_session=True,
    )
    until = time.monotonic() + 60
    while not (tmp_path / "began").exists():
        assert time.monotonic() < until and program.poll() is None, "The command never began."
        time.sleep(0.02)
    # A terminal sends Ctrl-C to every program in the foreground, and this person presses it twice. The
    # command is a fifth of a second into its own ending by the second, which breaks that off, as it would
    # in a terminal, so only the program that waits for it is told again.
    os.killpg(program.pid, signal.SIGINT)
    time.sleep(0.2)
    os.kill(program.pid, signal.SIGINT)
    assert program.wait(timeout=60) == 3


def test_a_command_that_takes_too_long_is_stopped(tmp_path: Path) -> None:
    done = run_command([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path, timeout=0.3)
    assert done.code == 124 and "didn't finish in" in done.output
    assert run_command([str(tmp_path / "none")], cwd=tmp_path).code == 127


# The rest of a deploy, run from the test copy.


def test_a_deploy_moves_the_live_copy_and_lets_it_go(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path, origin: Path
) -> None:
    before = head(live_copy)
    finish(staged, shell, said)

    _, target = staged
    assert head(live_copy) == target != before
    assert (live_copy / "feature.py").is_file()
    assert shell.names == [
        "fast tests",
        "slow tests",
        "rehearsal swish db migrate",
        "rehearsal swish db seed",
        "uv sync --locked in the live copy",
        "live swish doctor",
        "live swish db migrate",
        "live swish db seed",
        "live swish db copy",
    ]
    assert not (home / "swish_sim_live.hold").exists()
    # The tag gives the date and the time, in Eastern, and GitHub has it too.
    assert tags(live_copy) == ["deploy-2025-11-19-0605"]
    assert tags(origin) == ["deploy-2025-11-19-0605"]
    assert head(live_copy, "deploy-2025-11-19-0605^{commit}") == target
    assert "Done. The live copy is at" in said[-1]
    # The live copy can start a program again.
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    check_start(paths, read_checkout(paths))


def test_each_program_is_started_for_its_own_copy(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    runtime, _ = staged
    finish(staged, shell, said)
    by_name = {call.name: call for call in shell.calls}

    # The fast tests share the cores, as the checks on GitHub run them. The slow tests, which time
    # real waits, run afterwards with the computer to themselves.
    python = str(runtime.paths.checkout / ".venv" / "bin" / "python")
    fast, slow = by_name["fast tests"], by_name["slow tests"]
    assert fast.arguments == (
        python, "-m", "pytest", "-q", "-n", "auto", "--dist", "worksteal", "-m", "not slow"
    )  # fmt: skip
    assert slow.arguments == (python, "-m", "pytest", "-q", "-m", "slow")
    for tests in (fast, slow):
        assert tests.cwd == runtime.paths.checkout
        assert "SWISH_ENV" not in tests.env and STAGE_VARIABLE not in tests.env

    # The rehearsal is the test copy's code on a database in a temporary home, never the real one.
    rehearsal = by_name["rehearsal swish db migrate"]
    assert rehearsal.arguments[0] == str(runtime.paths.checkout / ".venv" / "bin" / "swish")
    assert not Path(rehearsal.env["SWISH_HOME"]).is_relative_to(home)
    # It has every core, as the live copy will: the tests' one thread for DuckDB isn't passed on.
    assert os.environ[THREADS_VARIABLE] == "1"
    assert all(THREADS_VARIABLE not in call.env for call in shell.calls)

    sync = by_name["uv sync --locked in the live copy"]
    assert sync.arguments == ("uv", "sync", "--locked", "--no-dev")
    assert "VIRTUAL_ENV" not in sync.env

    # Changes under data/live are made by the live copy's own program.
    for name in ("live swish doctor", "live swish db migrate", "live swish db seed", "live swish db copy"):
        call = by_name[name]
        assert call.arguments[0] == str(live_copy / ".venv" / "bin" / "swish")
        assert call.cwd == live_copy
        assert call.env["SWISH_ENV"] == "live"
        assert call.env["SWISH_HOME"] == str(home)
        assert call.env[DEPLOY_VARIABLE] == "1"


@pytest.mark.parametrize(
    ("failing", "ran"), [("fast tests", ["fast tests"]), ("slow tests", ["fast tests", "slow tests"])]
)
def test_a_failing_test_changes_nothing(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    home: Path,
    live_copy: Path,
    origin: Path,
    failing: str,
    ran: list[str],
) -> None:
    before = head(live_copy)
    shell.ends[failing] = Done(1)
    with pytest.raises(DeployError, match=rf"The {failing} failed at .* nothing was changed"):
        finish(staged, shell, said)
    assert head(live_copy) == before
    assert not (live_copy / "feature.py").exists()
    assert shell.names == ran
    assert not (home / "swish_sim_live.hold").exists()
    assert tags(live_copy) == [] and tags(origin) == []


def test_a_migration_that_fails_its_rehearsal_changes_nothing(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    before = head(live_copy)
    shell.ends["rehearsal swish db migrate"] = Done(1, "0005_add_job_runs.sql failed and nothing was kept.")
    with pytest.raises(DeployError, match=r"failed on an empty database, so nothing was changed") as stopped:
        finish(staged, shell, said)
    assert "0005_add_job_runs.sql failed" in str(stopped.value)
    assert head(live_copy) == before
    assert shell.names == ["fast tests", "slow tests", "rehearsal swish db migrate"]
    assert not (home / "swish_sim_live.hold").exists()


def test_the_rehearsal_runs_on_a_copy_of_the_live_database(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path
) -> None:
    live = make_paths(home, Environment.LIVE, LIVE_COPY)
    live.db.mkdir(parents=True)
    live.database_file.write_bytes(b"the live database")
    live.database_lock_file.touch()
    seen: list[bytes] = []

    def look(call: Call) -> None:
        seen.append((Path(call.env["SWISH_HOME"]) / "data" / "test" / "db" / "swish.duckdb").read_bytes())

    shell.during["rehearsal swish db migrate"] = look
    finish(staged, shell, said)
    assert seen == [b"the live database"]
    assert "on a copy of the live database" in "\n".join(said)
    assert live.database_file.read_bytes() == b"the live database"
    assert sorted(file.name for file in live.db.iterdir()) == ["swish.duckdb", "swish.duckdb.lock"]


def test_going_back_across_a_migration_is_refused_before_anything_moves(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    """The live database has a migration that the commit being deployed doesn't have. No code of that commit
    could open it, so the lanes would do nothing until it was put right by hand."""
    runtime, _ = staged
    live = make_paths(home, Environment.LIVE, LIVE_COPY)
    live.db.mkdir(parents=True)
    migrate(replace(live, checkout=REPO_ROOT))
    older = runtime.paths.checkout / "database" / "migrations"
    shutil.copytree(REPO_ROOT / "database" / "migrations", older, dirs_exist_ok=True)
    sorted(older.glob("*.sql"))[-1].unlink()

    def rehearse(call: Call) -> None:
        # The real step, as the commit's own swish would run it on the copy.
        rehearsal = Paths(Environment.TEST, Path(call.env["SWISH_HOME"]), runtime.paths.checkout)
        try:
            migrate(rehearsal)
        except SwishError as error:
            shell.ends[call.name] = Done(1, str(error))

    shell.during["rehearsal swish db migrate"] = rehearse
    before = head(live_copy)
    with pytest.raises(DeployError, match="on a copy of the live database, so nothing was changed") as why:
        finish(staged, shell, said)
    assert sorted((REPO_ROOT / "database" / "migrations").glob("*.sql"))[-1].stem in str(why.value)
    assert head(live_copy) == before and not (home / "swish_sim_live.hold").exists()


def test_check_stops_before_the_live_copy_is_touched(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    before = head(live_copy)
    finish(staged, shell, said, check=True)
    assert head(live_copy) == before
    assert shell.names == [
        "fast tests",
        "slow tests",
        "rehearsal swish db migrate",
        "rehearsal swish db seed",
    ]
    assert "Nothing was changed" in said[-1]
    assert tags(live_copy) == []


def test_the_live_copy_is_held_while_it_moves(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    hold = home / "swish_sim_live.hold"
    held: dict[str, bool] = {}
    for name in (
        "fast tests",
        "slow tests",
        "rehearsal swish db seed",
        "uv sync --locked in the live copy",
        "live swish db seed",
    ):
        shell.during[name] = lambda call: held.update({call.name: hold.exists()})
    finish(staged, shell, said)
    assert held == {
        "fast tests": False,
        "slow tests": False,
        "rehearsal swish db seed": False,
        "uv sync --locked in the live copy": True,
        "live swish db seed": True,
    }


def test_a_deploy_waits_for_a_running_live_program(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    home: Path,
    live_copy: Path,
    a_running_program: IO[str],
) -> None:
    runtime, target = staged

    class ProgramEndsAfterThreeSeconds(FakeClock):
        def sleep(self, seconds: float) -> None:
            super().sleep(seconds)
            if len(self.slept) == 3:
                a_running_program.close()

    clock = ProgramEndsAfterThreeSeconds()
    deploy.finish(runtime, clock, said.append, commit=target, shell=shell)
    assert clock.slept == [1.0, 1.0, 1.0]
    assert head(live_copy) == target
    assert sum("Waiting for `swish lane bulk` to end" in line for line in said) == 1


def test_a_program_that_keeps_running_stops_the_deploy(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    home: Path,
    live_copy: Path,
    a_running_program: IO[str],
) -> None:
    before = head(live_copy)
    with pytest.raises(
        DeployError, match=r"Still running after 30 seconds: `swish lane bulk` \(process 4242\)"
    ):
        finish(staged, shell, said, wait_seconds=30)
    assert head(live_copy) == before
    assert not (home / "swish_sim_live.hold").exists()
    assert "uv sync --locked in the live copy" not in shell.names


def test_a_deploy_stopped_while_it_waits_lets_the_live_copy_go(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    home: Path,
    live_copy: Path,
    a_running_program: IO[str],
) -> None:
    runtime, target = staged

    class CtrlC(FakeClock):
        def sleep(self, seconds: float) -> None:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        deploy.finish(runtime, CtrlC(), said.append, commit=target, shell=shell)
    assert not (home / "swish_sim_live.hold").exists()
    assert head(live_copy) != target


def test_an_environment_that_cannot_be_built_puts_the_live_copy_back(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    before = head(live_copy)
    ends = iter([Done(2, "error: the lock file needs to be updated"), Done(0)])
    shell.during["uv sync --locked in the live copy"] = lambda call: shell.ends.update(
        {call.name: next(ends)}
    )
    with pytest.raises(DeployError, match="The live copy is back at") as stopped:
        finish(staged, shell, said)
    assert "the lock file needs to be updated" in str(stopped.value)
    assert head(live_copy) == before
    assert shell.names.count("uv sync --locked in the live copy") == 2
    assert not (home / "swish_sim_live.hold").exists()
    assert tags(live_copy) == []


def test_a_failed_doctor_puts_the_live_copy_back(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path
) -> None:
    before = head(live_copy)
    shell.ends["live swish doctor"] = Done(1, "FAIL  settings file  can be read by other users")
    with pytest.raises(DeployError, match="The live copy is back at"):
        finish(staged, shell, said)
    assert head(live_copy) == before
    assert "live swish db migrate" not in shell.names
    assert not (home / "swish_sim_live.hold").exists()


@pytest.mark.parametrize("fails", ["db migrate", "db seed", "db copy"])
def test_a_step_that_fails_on_the_live_database_leaves_the_live_copy_held(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    home: Path,
    live_copy: Path,
    fails: str,
) -> None:
    _, target = staged
    shell.ends[f"live swish {fails}"] = Done(1, "The disk is full.")
    with pytest.raises(DeployError, match="it stays held and nothing starts from it"):
        finish(staged, shell, said)
    assert head(live_copy) == target
    assert (home / "swish_sim_live.hold").is_file()
    assert tags(live_copy) == []

    # Running the deploy again, once the cause is fixed, finishes the move and lets the live copy go.
    del shell.ends[f"live swish {fails}"]
    finish(staged, shell, said)
    assert "An earlier deploy stopped part way" in "\n".join(said)
    assert not (home / "swish_sim_live.hold").exists()
    assert len(tags(live_copy)) == 1


@pytest.mark.parametrize("fails", ["uv sync --locked in the live copy", "live swish doctor"])
def test_a_live_copy_that_was_held_before_the_deploy_stays_held_when_it_goes_back(
    staged: tuple[Runtime, str],
    shell: FakeShell,
    said: list[str],
    home: Path,
    live_copy: Path,
    fails: str,
) -> None:
    _, target = staged
    shell.ends["live swish db migrate"] = Done(1, "0005_add_job_runs.sql failed")
    with pytest.raises(DeployError, match="it stays held and nothing starts from it"):
        finish(staged, shell, said)

    # The next deploy stops before it gets as far as the database, which is still part way.
    ends = iter([Done(1, "the network is down"), Done(0)])
    shell.during[fails] = lambda call: shell.ends.update({call.name: next(ends)})
    with pytest.raises(DeployError, match=r"The live copy is back at \w+, and stays held") as stopped:
        finish(staged, shell, said)
    assert "the network is down" in str(stopped.value) and "running again" not in str(stopped.value)
    assert head(live_copy) == target
    assert (home / "swish_sim_live.hold").is_file()


def test_a_tag_that_cannot_be_pushed_does_not_fail_the_deploy(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], home: Path, live_copy: Path, origin: Path
) -> None:
    git(live_copy, "remote", "set-url", "--push", "origin", str(home / "nowhere.git"))
    finish(staged, shell, said)
    assert tags(live_copy) == ["deploy-2025-11-19-0605"] and tags(origin) == []
    assert f"git -C {live_copy} push origin deploy-2025-11-19-0605" in "\n".join(said)
    assert not (home / "swish_sim_live.hold").exists()


def test_the_live_copy_is_let_go_before_the_tag_is_pushed(
    staged: tuple[Runtime, str], said: list[str], home: Path, live_copy: Path
) -> None:
    """GitHub may take two minutes to answer, and the lanes miss timed pulls while the copy is held."""
    held: list[bool] = []

    class Slow(FakeShell):
        def __call__(self, arguments: Sequence[str], **how: Any) -> Done:
            if "push" in arguments:
                held.append((home / "swish_sim_live.hold").exists())
            return super().__call__(arguments, **how)

    finish(staged, Slow(), said)
    assert held == [False] and tags(live_copy) == ["deploy-2025-11-19-0605"]


def test_a_second_deploy_in_the_same_minute_gets_its_own_tag(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], live_copy: Path
) -> None:
    finish(staged, shell, said)
    finish(staged, shell, said)
    assert tags(live_copy) == ["deploy-2025-11-19-0605", "deploy-2025-11-19-0605-2"]


def test_the_second_half_is_not_run_by_hand(
    staged: tuple[Runtime, str], shell: FakeShell, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STAGE_VARIABLE)
    with pytest.raises(DeployError, match="`swish deploy` starts it"):
        finish(staged, shell, said)
    assert shell.calls == []


# The start of a deploy, run from the working clone.


def begin(
    home: Path,
    shell: FakeShell,
    said: list[str],
    *,
    commit: str | None = None,
    check: bool = False,
    wait_seconds: int = 120,
) -> int:
    runtime = dev_runtime(home, home / "swish_sim")
    return deploy.begin(
        runtime, FakeClock(), said.append, commit=commit, check=check, wait_seconds=wait_seconds, shell=shell
    )


def test_the_start_hands_over_to_a_test_copy_of_the_newest_commit_on_main(
    home: Path, origin: Path, live_copy: Path, shell: FakeShell, said: list[str]
) -> None:
    before = head(live_copy)
    target = push_to_main(home, origin, "feature.py")
    seen: dict[str, bool | str] = {}

    def look(call: Call) -> None:
        seen["has the new file"] = (call.cwd / "feature.py").is_file()
        seen["commit"] = head(call.cwd)
        seen["stage"] = call.env[STAGE_VARIABLE]

    shell.during["swish deploy-staged"] = look
    shell.ends["swish deploy-staged"] = Done(3)
    assert begin(home, shell, said, wait_seconds=45) == 3

    assert shell.names == ["uv sync --locked in the test copy", "swish deploy-staged"]
    sync, handed = shell.calls
    assert sync.arguments == ("uv", "sync", "--locked")
    assert handed.cwd == sync.cwd
    assert handed.arguments == (
        str(handed.cwd / ".venv" / "bin" / "swish"), "deploy-staged", "--commit", target, "--wait", "45",
    )  # fmt: skip
    assert seen == {"has the new file": True, "commit": target, "stage": str(handed.cwd)}
    assert "SWISH_ENV" not in handed.env and handed.env["SWISH_HOME"] == str(home)
    # The start itself only fetched. The test copy is gone once the deploy ends.
    assert head(live_copy) == before
    assert head(live_copy, "origin/main") == target
    assert not handed.cwd.exists()
    assert "1 commit ahead" in "\n".join(said)


def test_check_and_a_named_commit_are_passed_on(
    home: Path, origin: Path, live_copy: Path, shell: FakeShell, said: list[str]
) -> None:
    first = push_to_main(home, origin, "one.py")
    push_to_main(home, origin, "two.py")
    assert begin(home, shell, said, commit=first[:10], check=True) == 0
    handed = shell.calls[-1]
    assert handed.arguments[2:] == ("--commit", first, "--wait", "120", "--check")


def test_a_commit_that_is_not_on_main_is_refused(
    home: Path, origin: Path, live_copy: Path, shell: FakeShell, said: list[str]
) -> None:
    (live_copy / "hotfix.py").write_text("x = 1\n")
    git(live_copy, "add", "-A")
    git(live_copy, "commit", "--quiet", "-m", "a fix made in the live copy")
    with pytest.raises(DeployError, match="isn't on origin/main"):
        begin(home, shell, said, commit=head(live_copy))
    assert shell.calls == []


def test_a_live_copy_edited_by_hand_is_refused(
    home: Path, origin: Path, live_copy: Path, shell: FakeShell, said: list[str]
) -> None:
    push_to_main(home, origin, "feature.py")
    (live_copy / "hotfix.py").write_text("print('quick fix')\n")
    with pytest.raises(DeployError, match="files changed by hand") as stopped:
        begin(home, shell, said)
    assert "hotfix.py" in str(stopped.value)
    assert shell.calls == []
    assert (live_copy / "hotfix.py").is_file()


def test_a_deploy_needs_a_live_copy(home: Path, shell: FakeShell, said: list[str]) -> None:
    home.mkdir()
    with pytest.raises(DeployError, match="There is no live copy at"):
        begin(home, shell, said)


def test_a_deploy_is_started_from_the_working_clone(
    home: Path, live_copy: Path, shell: FakeShell, said: list[str]
) -> None:
    for environment, checkout in [(Environment.LIVE, live_copy), (Environment.DEV, live_copy)]:
        paths = Paths(environment=environment, home=home, checkout=checkout)
        runtime = Runtime(
            paths=paths, checkout=read_checkout(paths), settings=dev_runtime(home, home).settings
        )
        with pytest.raises(DeployError, match="is run from the working clone"):
            deploy.begin(runtime, FakeClock(), said.append, shell=shell)
    assert shell.calls == []


def test_one_deploy_at_a_time(home: Path, live_copy: Path, shell: FakeShell, said: list[str]) -> None:
    paths = make_paths(home, Environment.DEV)
    with paths.deploy_lock_file.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(DeployError, match="Another deploy is running"):
            begin(home, shell, said)
    assert begin(home, shell, said) == 0


def test_an_environment_that_cannot_be_built_stops_the_start(
    home: Path, origin: Path, live_copy: Path, shell: FakeShell, said: list[str]
) -> None:
    push_to_main(home, origin, "feature.py")
    shell.ends["uv sync --locked in the test copy"] = Done(2, "error: the lock file needs to be updated")
    with pytest.raises(DeployError, match="nothing was changed") as stopped:
        begin(home, shell, said)
    assert "the lock file needs to be updated" in str(stopped.value)
    assert shell.names == ["uv sync --locked in the test copy"]
