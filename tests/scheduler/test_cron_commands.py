"""`swish cron show`, `install` and `remove`, and `swish live`, which runs a command in the live copy."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import SwishError, cron, start
from tests.common.test_cron import OTHER_WAKES, WAKE_SET

MINE = "MAILTO=me\n0 3 * * * /usr/local/bin/backup\n"


class Crontab:
    """Stands in for this user's crontab."""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.written = 0

    def write(self, text: str) -> None:
        self.text = text
        self.written += 1


@pytest.fixture
def crontab(home: Path, monkeypatch: pytest.MonkeyPatch) -> Crontab:
    """A Mac with a crontab of its own lines and the wake time set, in a home `doctor` has set up."""
    table = Crontab(MINE)
    monkeypatch.setattr(cron, "read_crontab", lambda: table.text)
    monkeypatch.setattr(cron, "write_crontab", table.write)
    monkeypatch.setattr(cron, "read_wake_schedule", lambda: WAKE_SET)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    return table


@pytest.fixture
def live_swish(home: Path) -> Path:
    """A live copy whose swish only says how it was started."""
    program = home / "swish_sim_live" / ".venv" / "bin" / "swish"
    program.parent.mkdir(parents=True)
    program.write_text('#!/bin/sh\necho "$SWISH_ENV $(pwd -P) $*" > "$SWISH_HOME/said"\n[ "$1" != fail ]\n')
    program.chmod(0o755)
    return program


def swish(*arguments: str, answer: str | None = None) -> tuple[int, str]:
    result = CliRunner().invoke(app, list(arguments), input=answer)
    return result.exit_code, result.output


def test_show_prints_the_lines_and_says_what_is_set(crontab: Crontab, live_swish: Path) -> None:
    code, output = swish("cron", "show")

    paths = start().paths
    assert code == 0 and output.startswith(cron.block(paths) + "\n\n")
    assert "cron: the crontab doesn't start the lanes, so nothing runs by itself." in output
    assert "wake: the laptop wakes at 05:55 every day." in output
    assert crontab.written == 0


def test_install_asks_first_and_keeps_the_other_lines(crontab: Crontab, live_swish: Path) -> None:
    code, output = swish("cron", "install", answer="n\n")
    assert code == 1 and "Nothing was changed." in output
    assert crontab.text == MINE

    code, output = swish("cron", "install", answer="y\n")

    paths = start().paths
    assert code == 0, output
    assert "These lines go into your crontab:" in output and cron.lane_line(paths, "fetch") in output
    assert "Done. `uv run swish live status` shows the lanes starting." in output
    assert "To stop them: `uv run swish live pause --all`, or `uv run swish cron remove`." in output
    assert "One thing is left" not in output
    assert crontab.text == MINE + "\n" + cron.block(paths) + "\n"
    assert "cron: the crontab starts all four lanes from the live copy." in swish("cron", "show")[1]

    # A second install has nothing to do.
    assert swish("cron", "install") == (0, "The crontab already has the four lines. Nothing to do.\n")
    assert crontab.written == 1


def test_install_says_when_the_wake_time_is_still_to_set(
    crontab: Crontab, live_swish: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cron, "read_wake_schedule", lambda: OTHER_WAKES)

    code, output = swish("cron", "install", "--yes")

    assert code == 0 and crontab.written == 1
    assert "One thing is left, which needs your password: no daily wake at 05:55 is set" in output
    assert "Run `sudo pmset repeat wakeorpoweron MTWRFSU 05:55:00`." in output


def test_install_needs_a_live_copy_and_a_crontab_tool(
    crontab: Crontab, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output = swish("cron", "install", "--yes")
    assert code == 1 and "cron would have nothing to start. Run `uv run swish deploy` first." in output

    program = home / "swish_sim_live" / ".venv" / "bin" / "swish"
    program.parent.mkdir(parents=True)
    program.write_text("")
    monkeypatch.setattr(cron, "read_crontab", lambda: None)
    code, output = swish("cron", "install", "--yes")
    assert code == 1 and "This computer has no crontab tool" in output
    assert crontab.written == 0


def test_install_brings_older_lines_up_to_date(crontab: Crontab, live_swish: Path) -> None:
    paths = start().paths
    crontab.text = cron.with_block(MINE, paths).replace(" lane bulk >> ", " lane bulk > ")

    assert swish("cron", "install", "--yes")[0] == 0

    assert crontab.text == cron.with_block(MINE, paths) and crontab.text.count(cron.BEGIN) == 1


def test_remove_takes_only_the_swish_lines_out(crontab: Crontab, live_swish: Path) -> None:
    assert swish("cron", "remove") == (0, "The crontab has no swish lines. Nothing to do.\n")
    swish("cron", "install", "--yes")

    code, output = swish("cron", "remove")

    assert code == 0 and output.startswith("The lines are out of the crontab.")
    assert crontab.text == MINE
    # A crontab that held nothing else is left empty.
    crontab.text = ""
    swish("cron", "install", "--yes")
    swish("cron", "remove")
    assert crontab.text == ""


def test_live_runs_a_command_with_the_live_copys_own_swish(home: Path, live_swish: Path) -> None:
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    code, output = swish("live", "pause", "--all")

    # It ran in the live copy's folder as live, whatever environment this command was started in.
    assert code == 0, output
    assert (home / "said").read_text() == f"live {(home / 'swish_sim_live').resolve()} pause --all\n"
    # The command's own exit code is passed on.
    assert swish("live", "fail")[0] == 1

    code, output = swish("live")
    assert code == 2 and "Say which command to run there, such as `swish live status`." in output


def test_live_says_when_there_is_no_live_copy(home: Path) -> None:
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    code, output = swish("live", "status")
    assert code == 1 and "There is no live copy with an environment at" in output


def test_a_crontab_that_can_not_be_read_or_understood_is_never_written(
    crontab: Crontab, live_swish: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crontab.text = f"{MINE}{cron.BEGIN}\n0 4 * * * /usr/local/bin/another\n"
    for command in (["cron", "install", "--yes"], ["cron", "remove"]):
        assert "not the one that ends them" in str(CliRunner().invoke(app, command).exception)

    def refused() -> str:
        raise SwishError("The crontab could not be read: Operation not permitted")

    monkeypatch.setattr(cron, "read_crontab", refused)
    for command in (["cron", "install", "--yes"], ["cron", "remove"], ["cron", "show"]):
        assert "Operation not permitted" in str(CliRunner().invoke(app, command).exception)
    assert crontab.written == 0
