"""The swish command, which gathers each component's commands.

A component adds its commands in ``create_app`` once it has a ``cli.py`` of its own.
"""

import platform
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

import swish
from swish.archive import cli as archive_cli
from swish.backtest import cli as backtest_cli
from swish.collectors import cli as collectors_cli
from swish.common import StartupError, SwishError, start
from swish.common import cli as common_cli
from swish.db import cli as db_cli
from swish.features import cli as features_cli
from swish.parsers import cli as parsers_cli
from swish.pricer import cli as pricer_cli
from swish.scheduler import cli as scheduler_cli
from swish.simulator import cli as simulator_cli
from swish.ui import cli as ui_cli

# Commands that must run when the setup is broken, because they are how it gets fixed.
_STARTS_ITSELF = frozenset({"doctor"})


def _print_version(requested: bool) -> None:
    """Print the version, and which checkout and environment this command runs from."""
    if not requested:
        return
    typer.echo(f"swish {version('swish')}")
    typer.echo(f"  code    {Path(swish.__file__).resolve().parent}")
    typer.echo(f"  env     {sys.prefix}")
    typer.echo(f"  python  {platform.python_version()}")
    raise typer.Exit


def _start(
    context: typer.Context,
    _version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_print_version,
            is_eager=True,
            help="Show the version, and the checkout and environment this command runs from.",
        ),
    ] = False,
) -> None:
    """Start any part of swish. Cron, the jobs file and a person at the keyboard all use this command.

    Before a command runs, swish finds its paths, runs the environment guard and checks every setting.
    The command then reads them from ``context.obj``, a ``swish.common.Runtime``.
    """
    # What follows a "--" is another command's, as in `swish live -- status --help`.
    own = sys.argv[1:]
    own = own[: own.index("--")] if "--" in own else own
    if context.invoked_subcommand in _STARTS_ITSELF or "--help" in own:
        return
    if context.obj is not None:
        # A lane running a job hands the job's command the runtime it started with.
        return
    try:
        context.obj = start()
    except StartupError as error:
        typer.echo(f"swish can't start.\n{error}", err=True)
        raise typer.Exit(1) from None


def create_app() -> typer.Typer:
    """Build the swish command with every component's commands."""
    new_app = typer.Typer(
        name="swish",
        help="Swish: simulate NBA games, price props and game markets, and compare prices with the books.",
        no_args_is_help=True,
        add_completion=False,
    )
    new_app.callback()(_start)
    new_app.command()(common_cli.doctor)
    new_app.command()(scheduler_cli.lane)
    new_app.command()(scheduler_cli.run)
    new_app.command()(scheduler_cli.pause)
    new_app.command()(scheduler_cli.resume)
    new_app.command("status")(scheduler_cli.show_status)
    new_app.command("load-run-log", hidden=True)(scheduler_cli.load_run_log)
    new_app.command("keep-awake", hidden=True)(scheduler_cli.keep_awake)
    new_app.command("watch", hidden=True)(scheduler_cli.watch_command)
    new_app.command("pulse", hidden=True)(scheduler_cli.pulse_command)
    new_app.command("signal", hidden=True)(scheduler_cli.signal)
    new_app.command("morning-message", hidden=True)(scheduler_cli.morning_message)
    new_app.command("health")(scheduler_cli.health_command)
    new_app.command("alerts")(scheduler_cli.show_alerts)
    new_app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})(
        scheduler_cli.live
    )
    new_app.add_typer(scheduler_cli.cron_app, name="cron")
    new_app.add_typer(scheduler_cli.backup_app, name="backup")
    new_app.command("tidy", hidden=True)(scheduler_cli.tidy_command)
    new_app.command("request-runs", hidden=True)(scheduler_cli.request_runs_command)
    new_app.command("run-projections", hidden=True)(scheduler_cli.run_projections_command)
    new_app.command("refit")(scheduler_cli.refit_command)
    new_app.command()(scheduler_cli.deploy)
    new_app.command("deploy-staged", hidden=True)(scheduler_cli.deploy_staged)
    new_app.add_typer(db_cli.app, name="db")
    new_app.add_typer(archive_cli.app, name="archive")
    new_app.add_typer(collectors_cli.app, name="collect")
    new_app.add_typer(parsers_cli.app, name="parse")
    new_app.add_typer(features_cli.app, name="features")
    new_app.add_typer(backtest_cli.app, name="backtest")
    new_app.add_typer(simulator_cli.app, name="simulate")
    new_app.add_typer(pricer_cli.app, name="pricer")
    new_app.command("ui")(ui_cli.ui)
    return new_app


app = create_app()


def main() -> None:
    """Run the swish command. An error swish raised on purpose is shown as its message, with no traceback."""
    try:
        app()
    except SwishError as error:
        typer.echo(str(error), err=True)
        sys.exit(1)
