"""The scheduler's commands: the lanes cron starts, the commands for a person, and ``swish deploy``."""

import subprocess
from datetime import datetime
from typing import Annotated, cast

import typer

from swish.common import LANES, Clock, Lane, Runtime, SystemClock, cron
from swish.common.doctor import Status, check_cron, check_wake
from swish.scheduler import awake, job_runs, lanes, status
from swish.scheduler import deploy as deploying
from swish.scheduler.run_log import Run


def new_clock() -> Clock:
    """The clock the lanes read. A test puts its own in its place."""
    return SystemClock()


def _lane_names(runtime: Runtime, names: list[str] | None, default: tuple[Lane, ...]) -> list[Lane]:
    for name in names or []:
        if name not in runtime.settings.jobs.lanes:
            typer.echo(f"There is no lane called {name}. The lanes are {', '.join(LANES)}.", err=True)
            raise typer.Exit(2)
    return [cast(Lane, name) for name in names] if names else list(default)


def _run_summary(run: Run) -> str:
    target = f" for {run.target.isoformat()}" if run.target is not None else ""
    more = f": {run.message}" if run.message else ""
    return f"{run.job_name}{target}: {run.status}{more}"


def lane(
    context: typer.Context,
    name: Annotated[str, typer.Argument(help="fetch, react, run or bulk.")],
) -> None:
    """One start of a lane. Cron runs this every minute for each of the four lanes.

    The lane works out which of its jobs are due and not done, runs them and ends. If the lane is
    already working, or is paused, it ends at once.
    """
    runtime: Runtime = context.obj
    (chosen,) = _lane_names(runtime, [name], ())
    report = lanes.run_lane(runtime, new_clock(), chosen)
    for run in report.runs:
        typer.echo(_run_summary(run))


def run(
    context: typer.Context,
    job: Annotated[str, typer.Argument(help="A job in config/jobs.toml, such as load_run_log.")],
    day: Annotated[
        datetime | None,
        typer.Option(
            "--date", formats=["%Y-%m-%d"], help="The day to run a daily job for. Today if left out."
        ),
    ] = None,
) -> None:
    """Start one job now, under its lane's lock, so it can't collide with the timed one.

    The job runs whatever the run log says about it, and its run is logged as started by hand. If its
    lane is working, the command waits for it.
    """
    runtime: Runtime = context.obj
    done = lanes.run_by_hand(
        runtime, new_clock(), job, day.date() if day is not None else None, say=typer.echo
    )
    typer.echo(_run_summary(done))
    file = lanes.log_file(runtime.paths, done)
    if file is not None:
        typer.echo(f"Its log is {file}")
    if not done.done:
        raise typer.Exit(1)


def pause(
    context: typer.Context,
    names: Annotated[
        list[str] | None,
        typer.Argument(help="The lanes to pause. Left out: react, run and bulk, and not fetch."),
    ] = None,
    every: Annotated[bool, typer.Option("--all", help="Pause all four lanes, fetch among them.")] = False,
) -> None:
    """Pause the lanes for maintenance. A job that is running is left to finish.

    The fetch lane keeps going unless it is named or ``--all`` is given, because its pulls can't be
    made again later. `swish resume` undoes this.
    """
    runtime: Runtime = context.obj
    default = LANES if every else tuple(name for name in LANES if name != "fetch")
    now = new_clock().now()
    for name in _lane_names(runtime, names, default):
        fresh = lanes.pause(runtime.paths, name, now, "Run `swish resume` to let it work again.")
        typer.echo(f"{name}: paused" if fresh else f"{name}: was paused already")
    if not names and not every:
        typer.echo("fetch: left running, so no timed pull is missed")


def resume(
    context: typer.Context,
    names: Annotated[
        list[str] | None, typer.Argument(help="The lanes to resume. Left out: all four.")
    ] = None,
) -> None:
    """Let paused lanes work again. Each one picks up what is due at its next start."""
    runtime: Runtime = context.obj
    for name in _lane_names(runtime, names, LANES):
        was = lanes.resume(runtime.paths, name)
        typer.echo(f"{name}: resumed" if was else f"{name}: wasn't paused")


def show_status(context: typer.Context) -> None:
    """Show when each lane last started, what ran today and which daily jobs are not done."""
    runtime: Runtime = context.obj
    for line in status.lines(runtime, new_clock().now()):
        typer.echo(line)


def keep_awake(context: typer.Context) -> None:
    """Hold the laptop awake for the next two minutes if there is a reason to: it has just woken for
    the morning, or today has games still to tip. The fetch lane runs this every minute."""
    runtime: Runtime = context.obj
    reason = awake.reason_to_hold(runtime, new_clock().now())
    if reason is None:
        typer.echo("The laptop is free to sleep: there is nothing to stay awake for.")
    elif awake.hold():
        typer.echo(f"Holding the laptop awake, because {reason}.")
    else:
        typer.echo(f"The laptop should stay awake, because {reason}. This computer has no caffeinate.")


def live(context: typer.Context) -> None:
    """Run a swish command in the live copy: `swish live status`, `swish live pause`, and so on.

    It starts the live copy's own swish with SWISH_ENV=live, as cron does, so nothing in the working
    clone's code runs against the live data.
    """
    runtime: Runtime = context.obj
    program = runtime.paths.live_copy / ".venv" / "bin" / "swish"
    if not program.is_file():
        typer.echo(f"There is no live copy with an environment at {runtime.paths.live_copy}.", err=True)
        raise typer.Exit(1)
    if not context.args:
        typer.echo("Say which command to run there, such as `swish live status`.", err=True)
        raise typer.Exit(2)
    env = deploying.clean_environment(runtime.paths, SWISH_ENV="live")
    done = subprocess.run([str(program), *context.args], env=env, cwd=runtime.paths.live_copy, check=False)
    raise typer.Exit(done.returncode)


cron_app = typer.Typer(
    help="The crontab lines that start the four lanes from the live copy every minute.",
    no_args_is_help=True,
)


def _live_ready(runtime: Runtime) -> None:
    program = runtime.paths.live_copy / ".venv" / "bin" / "swish"
    if not program.is_file():
        typer.echo(
            f"There is no live copy with an environment at {runtime.paths.live_copy}, so cron would "
            "have nothing to start. Run `uv run swish deploy` first.",
            err=True,
        )
        raise typer.Exit(1)


def _crontab() -> str:
    crontab = cron.read_crontab()
    if crontab is None:
        typer.echo("This computer has no crontab tool, so there is nothing to install into.", err=True)
        raise typer.Exit(1)
    return crontab


@cron_app.command("show")
def cron_show(context: typer.Context) -> None:
    """Print the lines, and say whether the crontab has them and whether the wake time is set."""
    runtime: Runtime = context.obj
    typer.echo(cron.block(runtime.paths))
    typer.echo("")
    crontab = cron.read_crontab()
    wake_at = runtime.settings.jobs.laptop.wake_at
    for check in (check_cron(runtime.paths, crontab), check_wake(wake_at, cron.read_wake_schedule())):
        if check is not None:
            typer.echo(f"{check.name}: {check.detail}.")
    if crontab is None:
        typer.echo("This computer has no crontab tool, so the lines can't be installed here.")


@cron_app.command("install")
def cron_install(
    context: typer.Context,
    yes: Annotated[bool, typer.Option("--yes", help="Don't ask before changing the crontab.")] = False,
) -> None:
    """Put the four lines in this user's crontab, or bring them up to date. Other lines are kept.

    From the next minute, cron starts the lanes from the live copy and they run whatever is due.
    """
    runtime: Runtime = context.obj
    _live_ready(runtime)
    crontab = _crontab()
    if not cron.missing_lanes(crontab, runtime.paths):
        typer.echo("The crontab already has the four lines. Nothing to do.")
        return
    typer.echo("These lines go into your crontab:\n")
    typer.echo(cron.block(runtime.paths))
    typer.echo("\nFrom the next minute cron starts the four lanes from the live copy.")
    if not yes and not typer.confirm("Change the crontab?"):
        typer.echo("Nothing was changed.")
        raise typer.Exit(1)
    cron.write_crontab(cron.with_block(crontab, runtime.paths))
    typer.echo("Done. `uv run swish live status` shows the lanes starting.")
    typer.echo("To stop them: `uv run swish live pause --all`, or `uv run swish cron remove`.")
    wake = check_wake(runtime.settings.jobs.laptop.wake_at, cron.read_wake_schedule())
    if wake is not None and wake.status is not Status.OK:
        typer.echo(f"One thing is left, which needs your password: {wake.detail}.")


@cron_app.command("remove")
def cron_remove(context: typer.Context) -> None:
    """Take the four lines out of the crontab. Other lines are kept. Nothing then runs by itself."""
    crontab = _crontab()
    rest = cron.without_block(crontab)
    if rest == crontab.strip("\n"):
        typer.echo("The crontab has no swish lines. Nothing to do.")
        return
    cron.write_crontab(f"{rest}\n" if rest else "")
    typer.echo("The lines are out of the crontab. A lane that is working now finishes its job.")


def load_run_log(
    context: typer.Context,
    everything: Annotated[
        bool, typer.Option("--all", help="Read every file again, which rebuilds a table that was emptied.")
    ] = False,
) -> None:
    """Bring the database's copy of the run log up to date from the files the lanes write."""
    runtime: Runtime = context.obj
    written = job_runs.load(runtime.paths, everything)
    typer.echo(f"{written} {'run' if written == 1 else 'runs'} written to ops.job_runs.")


def deploy(
    context: typer.Context,
    commit: Annotated[
        str | None,
        typer.Option(
            "--commit",
            help="Deploy this commit, which must be on origin/main, and not the newest one. "
            "An earlier commit is a rollback.",
        ),
    ] = None,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Run the tests and rehearse the migrations, then stop. The live copy is fetched "
            "and otherwise left as it is.",
        ),
    ] = False,
    wait: Annotated[
        int,
        typer.Option(
            "--wait",
            min=0,
            help="How many seconds to wait for running live programs to end before giving up.",
        ),
    ] = deploying.DEFAULT_WAIT_SECONDS,
) -> None:
    """Move the live copy to the newest commit on main. Run it from the working clone.

    It tests that exact commit in a temporary copy, rehearses the migrations on a copy of the live
    database, then holds the live copy, moves it, rebuilds its environment, migrates the live
    database, loads the seed files and tags the commit. If a test fails, nothing changes.
    """
    runtime: Runtime = context.obj
    code = deploying.begin(runtime, SystemClock(), typer.echo, commit=commit, check=check, wait_seconds=wait)
    if code:
        raise typer.Exit(code)


def deploy_staged(
    context: typer.Context,
    commit: Annotated[str, typer.Option("--commit")],
    check: Annotated[bool, typer.Option("--check")] = False,
    wait: Annotated[int, typer.Option("--wait", min=0)] = deploying.DEFAULT_WAIT_SECONDS,
) -> None:
    """The second half of a deploy, which `swish deploy` starts from its test copy of the commit."""
    runtime: Runtime = context.obj
    deploying.finish(runtime, SystemClock(), typer.echo, commit=commit, check=check, wait_seconds=wait)
