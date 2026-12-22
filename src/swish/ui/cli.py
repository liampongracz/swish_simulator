"""The ``swish ui`` command, which serves the pages on this computer alone.

It hands over to Streamlit and is then the same program, so stopping one stops the other. Streamlit
isn't imported here: every swish command loads this file, and Streamlit takes a second to load.
"""

import os
import sys
from pathlib import Path
from typing import Annotated

import typer

from swish.common import Environment, Paths, Runtime
from swish.common.environment import ENV_VARIABLE
from swish.common.paths import HOME_VARIABLE

APP = Path(__file__).parent / "app.py"
# Only this computer can open the pages. There is no login, so this address is what keeps others out.
ADDRESS = "127.0.0.1"
PORT = 8501


def streamlit_command(environment: Environment, port: int, *, browser: bool) -> list[str]:
    """The command that serves the app. What matters is said here and not left to the config file, which
    Streamlit looks for in the folder it is started from.

    What follows ``--`` is given to the app. The app does nothing with it, and it makes the program call
    itself ``swish ui`` in the record of who had the database.
    """
    # In dev a page is drawn again when its file is saved. Live code only changes by a deploy, and to
    # take up half of one while it is being moved would be worse than to go on with the old.
    watcher = "none" if environment is Environment.LIVE else "auto"
    return [
        sys.executable, "-m", "streamlit", "run", str(APP),
        "--server.address", ADDRESS,
        "--server.port", str(port),
        "--server.headless", "false" if browser else "true",
        # Without this, the first start on a computer stops to ask for an email address.
        "--server.showEmailPrompt", "false",
        "--server.fileWatcherType", watcher,
        "--browser.gatherUsageStats", "false",
        # Leaves out the button that offers to host the app somewhere.
        "--client.toolbarMode", "minimal",
        "--", "ui",
    ]  # fmt: skip


def app_environment(paths: Paths, environ: dict[str, str]) -> dict[str, str]:
    """The environment the app starts with: this one, with the swish environment and the home folder
    this command found, so that the app can't come to another answer from another folder."""
    return {**environ, ENV_VARIABLE: paths.environment.value, HOME_VARIABLE: str(paths.home)}


def ui(
    context: typer.Context,
    port: Annotated[int, typer.Option(min=1, max=65535, help="The port to serve the pages on.")] = PORT,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Don't open the pages in the browser.")
    ] = False,
) -> None:
    """Serve the pages on this computer, and open them in the browser. Stop it with Ctrl+C.

    Nobody else can open them: they are served on 127.0.0.1 alone. The live pages are `swish live ui`,
    which can be left running. A deploy doesn't wait for it. Once one has moved the live copy, the pages
    ask for this command to be stopped and started again.
    """
    runtime: Runtime = context.obj
    command = streamlit_command(runtime.environment, port, browser=not no_browser)
    typer.echo(f"The {runtime.environment.value} pages are at http://{ADDRESS}:{port}. Stop with Ctrl+C.")
    sys.stdout.flush()
    os.chdir(runtime.paths.checkout)
    os.execve(command[0], command, app_environment(runtime.paths, dict(os.environ)))
