"""The swish command, which gathers each component's commands.

A component adds its group here once it has a ``cli.py`` of its own.
"""

import platform
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

import swish

app = typer.Typer(
    name="swish",
    help="Swish: simulate NBA games, price props and game markets, and compare the prices with the books.",
    no_args_is_help=True,
    add_completion=False,
)


def _print_version(requested: bool) -> None:
    """Print the version, and which checkout and environment this command runs from."""
    if not requested:
        return
    typer.echo(f"swish {version('swish')}")
    typer.echo(f"  code    {Path(swish.__file__).resolve().parent}")
    typer.echo(f"  env     {sys.prefix}")
    typer.echo(f"  python  {platform.python_version()}")
    raise typer.Exit


@app.callback()
def main(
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
    """Start any part of swish. Cron, the jobs file and a person at the keyboard all use this command."""
