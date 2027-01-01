"""The deploy command: moves the live copy to a commit pushed to main.

A deploy has two halves, and each runs from a different copy of the code.

1. **The start** runs from the working clone, on whatever branch it has checked out. It fetches main
   into the live copy, picks the commit, builds a test copy of exactly that commit in a temporary
   folder, with its own environment from the lock file, and hands over to it.
2. **The rest** runs from that test copy, so the steps that touch the live copy are always the ones in
   the commit being deployed: reviewed, pushed to main and about to be tested. It runs the tests,
   rehearses the migrations on a copy of the live database, holds the live copy, waits for running
   live programs to end, moves the live copy, rebuilds its environment, and has the live copy's own
   new code check the setup, migrate the database and load the seed files. Then it tags the commit
   and lets the live copy go.

Nothing is changed until the tests and the rehearsal have passed. Neither half writes under
``data/live``: every change there is made by the live copy's own program, started with
``SWISH_ENV=live``.
"""

import fcntl
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Protocol

from swish.common import (
    DEPLOY_VARIABLE,
    EASTERN,
    Clock,
    Environment,
    Paths,
    Runtime,
    SwishError,
    running,
)
from swish.db import THREADS_VARIABLE, copy_database

# Set by the start for the test copy it hands over to: the folder the test copy is in.
STAGE_VARIABLE = "SWISH_DEPLOY_STAGE"

MAIN = "refs/remotes/origin/main"
DEFAULT_WAIT_SECONDS = 120

# Left out of every program a deploy starts, so each one finds its own environment and checkout.
_NOT_PASSED_ON = (
    "SWISH_ENV",
    DEPLOY_VARIABLE,
    STAGE_VARIABLE,
    "VIRTUAL_ENV",
    "UV_PROJECT_ENVIRONMENT",
    "PYTHONPATH",
    "PYTHONHOME",
    # A count of threads set for this program isn't the test copy's or the live copy's: the tests
    # set their own, and the rehearsal and the live copy's commands have every core.
    THREADS_VARIABLE,
)

# The live copy's own commands, in the order a deploy runs them once the copy has moved.
# The last makes a fresh working copy, so the long readers never open one that lacks a new table.
_LIVE_STEPS = (("doctor",), ("db", "migrate"), ("db", "seed"), ("db", "copy"))


def clean_environment(paths: Paths, **extra: str) -> dict[str, str]:
    """The environment for a program started in another copy: this one's, without what names a copy."""
    env = {name: value for name, value in os.environ.items() if name not in _NOT_PASSED_ON}
    env["SWISH_HOME"] = str(paths.home)
    env.update(extra)
    return env


class DeployError(SwishError):
    """A deploy stopped. The message says what state the live copy is in."""


@dataclass(frozen=True)
class Done:
    """How a command ended. ``output`` is empty when the command wrote straight to the terminal."""

    code: int
    output: str = ""

    @property
    def ok(self) -> bool:
        return self.code == 0


class Shell(Protocol):
    """Runs one outside command: git, uv, pytest or a copy's own swish. A test passes its own."""

    def __call__(
        self,
        arguments: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        show: bool = False,
        timeout: float | None = None,
    ) -> Done: ...


def run_command(
    arguments: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    show: bool = False,
    timeout: float | None = None,
) -> Done:
    """Run a command and wait for it. With ``show`` its output goes to the terminal as it comes.

    Ctrl-C at the terminal reaches the command as well as this program. The command is left to end in its
    own way, and KeyboardInterrupt goes on once it has. ``subprocess.run`` would kill it after a quarter
    of a second: the rest of a deploy before it lets the live copy go, or a live command before it rolls
    back what it was writing.
    """
    try:
        process = subprocess.Popen(
            list(arguments),
            cwd=cwd,
            env=dict(env) if env is not None else None,
            stdout=None if show else subprocess.PIPE,
            stderr=None if show else subprocess.STDOUT,
            text=True,
        )
    except FileNotFoundError:
        return Done(127, f"{arguments[0]} isn't installed, or isn't on the PATH.")
    with process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            return Done(124, f"{arguments[0]} didn't finish in {timeout:.0f} seconds.")
        except KeyboardInterrupt:
            _wait_for_its_end(process)
            raise
        except BaseException:
            process.kill()
            raise
    return Done(process.returncode, (output or "").strip())


def _wait_for_its_end(process: "subprocess.Popen[str]") -> None:
    """Wait for a command that was told to stop. A second Ctrl-C reaches it too, and changes nothing here."""
    while True:
        try:
            process.communicate()
            return
        except KeyboardInterrupt:
            continue


Say = Callable[[str], None]


@dataclass(frozen=True)
class _Deploy:
    """What both halves of a deploy share."""

    paths: Paths
    clock: Clock
    say: Say
    shell: Shell

    @property
    def live(self) -> Path:
        return self.paths.live_copy

    def env(self, **extra: str) -> dict[str, str]:
        """The environment for a program the deploy starts: this one's, without what names a copy."""
        return clean_environment(self.paths, **extra)

    def git(self, *arguments: str, env: Mapping[str, str] | None = None, timeout: float = 120) -> Done:
        """Run git in the live copy."""
        return self.shell(["git", "-C", str(self.live), *arguments], cwd=self.live, env=env, timeout=timeout)

    def commit_of(self, name: str) -> str | None:
        done = self.git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        return done.output.strip() if done.ok and done.output.strip() else None


def _short(commit: str) -> str:
    return commit[:7]


def _indented(output: str) -> str:
    return "\n".join(f"    {line}" for line in output.splitlines()) if output else "    (it printed nothing)"


def _many(count: int, one: str) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {one}s"


@contextmanager
def _one_at_a_time(paths: Paths) -> Iterator[None]:
    """Hold the deploy lock. A second deploy is refused while the first works."""
    with paths.deploy_lock_file.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DeployError("Another deploy is running. Let it finish first.") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


# The start, which runs from the working clone.


def _check_place(runtime: Runtime) -> None:
    paths = runtime.paths
    if runtime.environment is not Environment.DEV or runtime.checkout.kind == "live copy":
        raise DeployError(
            "`swish deploy` is run from the working clone, with SWISH_ENV unset:\n"
            f"    cd {paths.working_clone} && uv run swish deploy\n"
            "It tests the commit before the live copy moves, and the live copy has no test tools."
        )


def _check_live_copy(deploy: _Deploy) -> None:
    top = deploy.git("rev-parse", "--show-toplevel") if deploy.live.is_dir() else Done(1)
    if not top.ok or Path(top.output.strip()).resolve() != deploy.live.resolve():
        raise DeployError(
            f"There is no live copy at {deploy.live} yet. deploy/README.md has the one command that makes it."
        )


def _pick_commit(deploy: _Deploy, asked: str | None) -> str:
    """The commit to deploy: the newest on main, or the one asked for if main holds it."""
    main = deploy.commit_of(MAIN)
    if main is None:
        raise DeployError(f"The live copy at {deploy.live} has no origin/main after the fetch.")
    if asked is None:
        return main
    target = deploy.commit_of(asked)
    if target is None:
        raise DeployError(f'git doesn\'t know a commit called "{asked}" in the live copy.')
    if not deploy.git("merge-base", "--is-ancestor", target, MAIN).ok:
        raise DeployError(
            f"Commit {_short(target)} isn't on origin/main. Only commits pushed to main can be "
            "deployed, so merge it first."
        )
    return target


def _describe(deploy: _Deploy, current: str, target: str) -> str:
    """One or two lines on what the deploy changes."""
    if current == target:
        return (
            f"The live copy is already at {_short(target)}. Deploying it again tests it, rebuilds its "
            "environment and brings the database up to date."
        )
    ahead = deploy.git("rev-list", "--count", f"{current}..{target}")
    behind = deploy.git("rev-list", "--count", f"{target}..{current}")
    if behind.ok and behind.output.strip() not in ("", "0"):
        how = f"{_many(int(behind.output), 'commit')} back: this is a rollback"
    elif ahead.ok and ahead.output.strip():
        how = f"{_many(int(ahead.output), 'commit')} ahead"
    else:
        how = "a different commit"
    lines = [f"The live copy is at {_short(current)}. Deploying {_short(target)}, {how}."]
    changed = deploy.git("diff", "--name-only", current, target, "--", "database/migrations", "uv.lock")
    if changed.ok:
        names = changed.output.split()
        migrations = sum(name.startswith("database/migrations/") for name in names)
        notes = []
        if migrations:
            notes.append(f"{_many(migrations, 'migration file')} changed")
        if "uv.lock" in names:
            notes.append("the packages change")
        if notes:
            lines.append(f"Between the two, {' and '.join(notes)}.")
    return "\n".join(lines)


def begin(
    runtime: Runtime,
    clock: Clock,
    say: Say,
    *,
    commit: str | None = None,
    check: bool = False,
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    shell: Shell = run_command,
) -> int:
    """The start of a deploy. Returns the exit code of the test copy, which does the rest."""
    _check_place(runtime)
    deploy = _Deploy(runtime.paths, clock, say, shell)
    _check_live_copy(deploy)
    with _one_at_a_time(deploy.paths):
        say("Fetching main from GitHub into the live copy.")
        fetched = deploy.git("fetch", "--quiet", "--tags", "origin", timeout=300)
        if not fetched.ok:
            raise DeployError(
                f"git couldn't fetch from GitHub, so nothing was changed.\n{_indented(fetched.output)}"
            )
        target = _pick_commit(deploy, commit)
        current = deploy.commit_of("HEAD")
        status = deploy.git("status", "--porcelain")
        if current is None or not status.ok:
            raise DeployError(f"git can't read the live copy at {deploy.live}, so nothing was changed.")
        if status.output:
            raise DeployError(
                f"The live copy at {deploy.live} has files changed by hand, so nothing was changed:\n"
                f"{_indented(status.output)}\n"
                "The live copy is never edited in place. Make the change in the working clone and push "
                "it to main. To set these files aside and put the live copy back as git has it:\n"
                f"    git -C {deploy.live} stash --include-untracked"
            )
        say(_describe(deploy, current, target))

        folder = Path(tempfile.mkdtemp(prefix="swish-deploy-")).resolve()
        try:
            stage = folder / "swish_sim_test_copy"
            say(f"Building a test copy of {_short(target)} in a temporary folder.")
            for arguments in (
                ["git", "clone", "--quiet", "--no-checkout", str(deploy.live), str(stage)],
                ["git", "-C", str(stage), "checkout", "--quiet", "--detach", target],
            ):
                cloned = shell(arguments, cwd=folder, timeout=300)
                if not cloned.ok:
                    raise DeployError(
                        "git couldn't make the test copy, so nothing was changed.\n"
                        f"{_indented(cloned.output)}"
                    )
            synced = shell(["uv", "sync", "--locked"], cwd=stage, env=deploy.env(), timeout=900)
            if not synced.ok:
                raise DeployError(
                    "uv couldn't build the test copy's environment from the lock file, so nothing "
                    f"was changed.\n{_indented(synced.output)}"
                )
            arguments = [
                str(stage / ".venv" / "bin" / "swish"),
                "deploy-staged",
                "--commit",
                target,
                "--wait",
                str(wait_seconds),
            ]
            if check:
                arguments.append("--check")
            handed = shell(arguments, cwd=stage, env=deploy.env(**{STAGE_VARIABLE: str(stage)}), show=True)
            return handed.code
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# The rest, which runs from the test copy.


def _check_stage(runtime: Runtime, commit: str) -> Path:
    stage = os.environ.get(STAGE_VARIABLE, "")
    checkout = runtime.checkout
    if (
        not stage
        or Path(stage).resolve() != checkout.root
        or runtime.environment is not Environment.DEV
        or checkout.commit != commit
        or not checkout.is_clean
    ):
        raise DeployError(
            "`swish deploy-staged` is the second half of a deploy, and `swish deploy` starts it. "
            "Run `uv run swish deploy` from the working clone."
        )
    return checkout.root


def _run_tests(deploy: _Deploy, stage: Path, target: str, current: str) -> None:
    """Run every test of the commit: the fast ones on every core at once, then the slow ones alone.

    The slow tests are kept out of the shared run because some of them time real waits, such as a
    wait for the database of under five seconds. Beside a worker busy on each core such a test could
    fail on a commit that is sound.
    """
    python = str(stage / ".venv" / "bin" / "python")
    rounds = (
        ("fast", "on every core at once", ["-n", "auto", "--dist", "worksteal", "-m", "not slow"]),
        ("slow", "one at a time", ["-m", "slow"]),
    )
    deploy.say(f"Testing {_short(target)}. This takes a few minutes.")
    for kind, how, options in rounds:
        deploy.say(f"Running the {kind} tests, {how}.")
        tested = deploy.shell(
            [python, "-m", "pytest", "-q", *options], cwd=stage, env=deploy.env(), show=True
        )
        if not tested.ok:
            raise DeployError(
                f"The {kind} tests failed at {_short(target)}, so nothing was changed. "
                f"The live copy is still at {_short(current)}."
            )


def _rehearse(deploy: _Deploy, stage: Path, target: str) -> None:
    """Apply the commit's migrations and seed files to a copy of the live database."""
    live = deploy.paths.for_reading(Environment.LIVE)
    with tempfile.TemporaryDirectory(prefix="swish-rehearsal-") as folder:
        rehearsal = Paths(environment=Environment.TEST, home=Path(folder) / "NBA_SIM", checkout=stage)
        rehearsal.db.mkdir(parents=True)
        if copy_database(live, rehearsal.writable(rehearsal.database_file)):
            deploy.say("Rehearsing the migrations and the seed files on a copy of the live database.")
            on = "a copy of the live database"
        else:
            deploy.say("There is no live database yet. Rehearsing its build from the migrations.")
            on = "an empty database"
        env = deploy.env(SWISH_ENV=Environment.TEST.value)
        env["SWISH_HOME"] = str(rehearsal.home)
        for step in (("db", "migrate"), ("db", "seed")):
            done = deploy.shell([str(stage / ".venv" / "bin" / "swish"), *step], cwd=stage, env=env)
            if not done.ok:
                raise DeployError(
                    f"`swish {' '.join(step)}` at {_short(target)} failed on {on}, so nothing was "
                    f"changed.\n{_indented(done.output)}"
                )


def _hold(deploy: _Deploy, target: str) -> bool:
    """Make the hold file. Returns whether one was already there, left by a deploy that didn't finish."""
    file = deploy.paths.live_hold_file
    left_over = file.exists()
    if left_over:
        deploy.say("An earlier deploy stopped part way and left the live copy held. This one carries on.")
    began = deploy.clock.now().astimezone(EASTERN)
    file.write_text(
        f"`swish deploy` is moving the live copy to commit {_short(target)}. "
        f"It began at {began:%-I:%M %p} Eastern on {began:%B %-d}.\n",
        encoding="utf-8",
    )
    return left_over


def _wait_for_programs(deploy: _Deploy, wait_seconds: int) -> list[str]:
    """Wait for the live programs that are running to end. Returns those still running at the limit."""
    live = deploy.paths.for_reading(Environment.LIVE)
    deadline = deploy.clock.now() + timedelta(seconds=wait_seconds)
    told: set[int] = set()
    while True:
        programs = running(live, deploy.clock)
        if not programs:
            return []
        for program in programs:
            if program.pid not in told:
                told.add(program.pid)
                started = program.started_at.astimezone(EASTERN)
                deploy.say(
                    f"Waiting for `{program.command}` to end. It started at "
                    f"{started:%-I:%M %p} Eastern (process {program.pid})."
                )
        if deploy.clock.now() >= deadline:
            return [f"`{program.command}` (process {program.pid})" for program in programs]
        deploy.clock.sleep(1.0)


def _move(deploy: _Deploy, commit: str) -> Done:
    """Check the live copy out at ``commit`` and rebuild its environment from that commit's lock file."""
    moved = deploy.git("checkout", "--quiet", "--detach", commit)
    if not moved.ok:
        return moved
    return deploy.shell(
        ["uv", "sync", "--locked", "--no-dev"], cwd=deploy.live, env=deploy.env(), timeout=900
    )


def _move_back(deploy: _Deploy, previous: str, why: str, left_over: bool) -> DeployError:
    """Put the live copy back where it was. Returns the error to raise, which says how that went.

    ``left_over`` says that the live copy was held before this deploy began. Its database may then be part
    way to a schema that the code it goes back to doesn't have, so it stays held."""
    back = _move(deploy, previous)
    if back.ok and left_over:
        return DeployError(
            f"{why}\nThe live copy is back at {_short(previous)}, and stays held: an earlier deploy stopped "
            "part way, so its database may not fit that code. Nothing starts from it. Once the cause is "
            "fixed, run the deploy again."
        )
    if back.ok:
        deploy.paths.live_hold_file.unlink(missing_ok=True)
        return DeployError(
            f"{why}\nThe live copy is back at {_short(previous)} and running again. Its data was not changed."
        )
    return DeployError(
        f"{why}\nThe live copy could not be put back at {_short(previous)} either:\n"
        f"{_indented(back.output)}\n"
        f"It stays held, so nothing starts from it. Once the cause is fixed, run the deploy again."
    )


def _tag(deploy: _Deploy, target: str, previous: str) -> str | None:
    """Tag the deployed commit with the date and time, and push the tag. Returns its name."""
    now = deploy.clock.now().astimezone(EASTERN)
    base = f"deploy-{now:%Y-%m-%d-%H%M}"
    name, number = base, 1
    while deploy.git("rev-parse", "--verify", "--quiet", f"refs/tags/{name}").ok:
        number += 1
        name = f"{base}-{number}"
    was = "the same commit" if previous == target else _short(previous)
    made = deploy.git(
        "-c",
        "user.name=swish deploy",
        "-c",
        "user.email=swish-deploy@localhost",
        "tag",
        "--annotate",
        name,
        target,
        "--message",
        f"Deployed {_short(target)} at {now:%-I:%M %p} Eastern on {now:%B %-d, %Y}. Before: {was}.",
    )
    if not made.ok:
        deploy.say(f"The deploy worked, but git couldn't make the tag {name}:\n{_indented(made.output)}")
        return None
    pushed = deploy.git(
        "push", "--quiet", "origin", f"refs/tags/{name}", env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    )
    if not pushed.ok:
        deploy.say(
            f"The tag {name} is in the live copy, but git couldn't push it to GitHub. To push it:\n"
            f"    git -C {deploy.live} push origin {name}"
        )
    return name


def finish(
    runtime: Runtime,
    clock: Clock,
    say: Say,
    *,
    commit: str,
    check: bool = False,
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    shell: Shell = run_command,
) -> None:
    """The rest of a deploy, run from the test copy of the commit being deployed."""
    stage = _check_stage(runtime, commit)
    deploy = _Deploy(runtime.paths, clock, say, shell)
    current = deploy.commit_of("HEAD")
    if current is None:
        raise DeployError(f"git can't read the live copy at {deploy.live}, so nothing was changed.")

    _run_tests(deploy, stage, commit, current)
    _rehearse(deploy, stage, commit)
    if check:
        say(
            f"Checked: {_short(commit)} passes its tests and its migrations apply. Nothing was changed. "
            "Run `uv run swish deploy` to deploy it."
        )
        return

    # From here on the live copy is held: nothing starts from it until the hold file is removed.
    left_over = _hold(deploy, commit)
    try:
        still_running = _wait_for_programs(deploy, wait_seconds)
    except BaseException:
        # Stopped while it waited, with Ctrl-C for one. Nothing has moved, so the live copy is let go.
        if not left_over:
            deploy.paths.live_hold_file.unlink(missing_ok=True)
        raise
    if still_running:
        if not left_over:
            deploy.paths.live_hold_file.unlink(missing_ok=True)
        raise DeployError(
            f"Still running after {wait_seconds} seconds: {', '.join(still_running)}. Nothing was "
            "changed. Run the deploy again when it has ended, or give it longer with `--wait 3600`."
        )

    say(f"Moving the live copy to {_short(commit)} and rebuilding its environment.")
    moved = _move(deploy, commit)
    if not moved.ok:
        why = f"The live copy couldn't be moved:\n{_indented(moved.output)}"
        raise _move_back(deploy, current, why, left_over)

    live_swish = str(deploy.live / ".venv" / "bin" / "swish")
    live_env = deploy.env(SWISH_ENV=Environment.LIVE.value, **{DEPLOY_VARIABLE: "1"})
    for step in _LIVE_STEPS:
        say(f"The live copy runs `swish {' '.join(step)}`.")
        done = shell([live_swish, *step], cwd=deploy.live, env=live_env, timeout=900)
        if done.ok:
            continue
        why = f"`swish {' '.join(step)}` failed in the live copy:\n{_indented(done.output)}"
        if step == _LIVE_STEPS[0]:
            # The doctor only looks, and makes missing folders, so the code can simply go back.
            raise _move_back(deploy, current, why, left_over)
        raise DeployError(
            f"{why}\nThe live copy is at {_short(commit)} and its database may be part way to the new "
            "schema, so it stays held and nothing starts from it. Once the cause is fixed, run the "
            f"deploy again. To go back instead, run `uv run swish deploy --commit {_short(current)}`, "
            "which works if the database was not changed."
        )

    # Before the tag, whose push waits on GitHub for up to two minutes. The live copy is whole by now, and
    # its lanes miss timed pulls for as long as it is held.
    deploy.paths.live_hold_file.unlink(missing_ok=True)
    tag = _tag(deploy, commit, current)
    say(
        f"Done. The live copy is at {_short(commit)}{f', tagged {tag}' if tag else ''}, "
        "and live programs start from it again."
    )
