"""``swish ui`` serves the pages to this computer alone, sends nothing to Streamlit, and holds up no
deploy."""

import http.client
import os
import socket
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Environment
from swish.ui import cli
from tests.helpers import REPO_ROOT, seeded_database

SAID: dict[str, dict[str, Any]] = {
    "server": {"address": "127.0.0.1", "headless": True, "showEmailPrompt": False},
    "browser": {"gatherUsageStats": False},
    "client": {"toolbarMode": "minimal"},
}


# The swish command, as its own small program.
START = "from swish.cli import main; main()"


def options(command: list[str]) -> dict[str, str]:
    """The options of a Streamlit command, up to what it hands to the app."""
    given = command[command.index("run") + 2 : command.index("--")]
    return dict(zip(given[::2], given[1::2], strict=True))


def test_the_config_file_keeps_the_app_on_this_computer() -> None:
    assert tomllib.loads((REPO_ROOT / ".streamlit" / "config.toml").read_text()) == SAID


@pytest.mark.parametrize("environment", [Environment.LIVE, Environment.DEV])
def test_the_command_says_all_the_config_file_does(environment: Environment) -> None:
    command = cli.streamlit_command(environment, 8600, browser=False)
    given = options(command)
    for section, values in SAID.items():
        for name, value in values.items():
            assert given[f"--{section}.{name}"] == (str(value).lower() if isinstance(value, bool) else value)
    assert given["--server.port"] == "8600"
    # Live code changes only by a deploy, and the app must not take up half of one.
    assert given["--server.fileWatcherType"] == ("none" if environment is Environment.LIVE else "auto")
    # The program calls itself by this in the record of who had the database.
    assert command[command.index("--") :] == ["--", "ui"]
    assert options(cli.streamlit_command(environment, 1, browser=True))["--server.headless"] == "false"


def test_swish_ui_hands_over_to_streamlit_with_the_same_home_and_environment(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    called: list[Any] = []
    monkeypatch.setattr(os, "execve", lambda *what: called.append(what))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KEPT", "yes")
    seeded_database(home)
    done = CliRunner().invoke(app, ["ui", "--port", "8600", "--no-browser"])
    assert done.exit_code == 0, done.output
    assert "The test pages are at http://127.0.0.1:8600." in done.output
    [(program, command, environ)] = called
    assert program == sys.executable and command == cli.streamlit_command(
        Environment.TEST, 8600, browser=False
    )
    assert (environ["SWISH_ENV"], environ["SWISH_HOME"], environ["KEPT"]) == ("test", str(home), "yes")
    assert Path.cwd() == REPO_ROOT


def test_no_other_command_waits_for_streamlit_to_load() -> None:
    code = "import sys, swish.cli; print('streamlit' in sys.modules, 'pandas' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["False", "False"]


def _free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


def _other_address() -> str | None:
    """An address of this computer that other computers could reach it by. Nothing is sent to find it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as one:
        try:
            one.connect(("192.0.2.1", 9))
        except OSError:
            return None
        found = str(one.getsockname()[0])
    return None if found.startswith("127.") else found


@pytest.fixture
def port(home: Path) -> Iterator[int]:
    """The app, served by the command itself on a port that was free."""
    seeded_database(home)
    port = _free_port()
    program = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from swish.cli import main; main()",
            "ui",
            "--port",
            str(port),
            "--no-browser",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and program.poll() is None:
            try:
                if ask(port, "/_stcore/health") == (200, "ok"):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            program.kill()
            pytest.fail(f"The app didn't start: {program.communicate()[0]}")
        yield port
    finally:
        program.terminate()
        program.wait(20)


def test_streamlit_takes_no_page_for_one_of_its_older_kind() -> None:
    """A folder called ``pages`` beside the app makes a server that has just started run the page a
    bookmark names by itself, without the app around it, which is what looks out for a deploy."""
    assert not (cli.APP.parent / "pages").exists()


def ask(port: int, path: str) -> tuple[int, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        answer = connection.getresponse()
        return answer.status, answer.read().decode()
    finally:
        connection.close()


def test_the_app_answers_on_this_computer_and_on_no_address_others_could_use(port: int) -> None:
    status, page = ask(port, "/")
    assert status == 200 and "<title>" in page
    other = _other_address()
    if other is None:
        pytest.skip("This computer has no address but its own.")
    with pytest.raises(OSError):
        socket.create_connection((other, port), timeout=5).close()
