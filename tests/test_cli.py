"""The swish command starts and reports where it runs from."""

import sys

from typer.testing import CliRunner

from swish.cli import app


def test_help_lists_the_command() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "swish" in result.output.lower()


def test_version_shows_the_checkout_and_environment() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.startswith("swish ")
    assert sys.prefix in result.output
