"""The scheduler's commands. For now that is ``swish deploy``."""

from typing import Annotated

import typer

from swish.common import Runtime, SystemClock
from swish.scheduler import deploy as deploying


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
