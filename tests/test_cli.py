"""The swish command starts, reports where it runs from, and refuses to start on a bad setup."""

import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from swish.cli import app, create_app, main
from swish.common import Environment, Runtime
from swish.db import cli as db_cli
from swish.db import queries
from tests.helpers import FAKE_KEY


def test_help_lists_the_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "doctor" in result.output


def test_version_shows_the_checkout_and_environment() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.startswith("swish ")
    assert sys.prefix in result.output


def test_doctor_sets_up_a_new_home_folder(home: Path) -> None:
    result = CliRunner().invoke(app, ["doctor"], env={"SWISH_ENV": "dev"})
    assert result.exit_code == 0, result.output
    assert "created" in result.output
    assert (home / "data" / "dev" / "db").is_dir()
    assert not (home / "data" / "live").exists()


def test_doctor_exits_with_an_error_when_a_check_fails(home: Path) -> None:
    result = CliRunner().invoke(app, ["doctor"], env={"SWISH_ENV": "live"})
    assert result.exit_code == 1
    assert "FAIL" in result.output


# Every other command goes through the start: paths, the guard and the settings.


def app_with_probe() -> tuple[typer.Typer, list[Runtime]]:
    """The real command plus one stand-in command, which records what it was started with."""
    started: list[Runtime] = []
    probe_app = create_app()

    @probe_app.command()
    def probe(context: typer.Context) -> None:
        started.append(context.obj)

    return probe_app, started


def test_a_command_is_handed_its_runtime(home: Path) -> None:
    probe_app, started = app_with_probe()
    result = CliRunner().invoke(probe_app, ["probe"])
    assert result.exit_code == 0, result.output
    [runtime] = started
    assert runtime.environment is Environment.TEST
    assert runtime.paths.home == home


def test_a_command_stops_on_an_unknown_setting(home: Path) -> None:
    (home / "settings").mkdir(parents=True)
    (home / "settings" / "config.toml").write_text(f'[odds_api]\nkee = "{FAKE_KEY}"\n')
    probe_app, started = app_with_probe()
    result = CliRunner().invoke(probe_app, ["probe"])
    assert result.exit_code == 1
    assert "swish can't start" in result.output
    assert "unknown setting odds_api.kee" in result.output
    assert FAKE_KEY not in result.output
    assert started == []


def test_a_live_command_stops_outside_the_live_copy() -> None:
    probe_app, started = app_with_probe()
    result = CliRunner().invoke(probe_app, ["probe"], env={"SWISH_ENV": "live"})
    assert result.exit_code == 1
    assert "runs only from the live copy" in result.output
    assert started == []


def test_help_for_a_command_works_when_the_setup_is_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["swish", "probe", "--help"])
    probe_app, _ = app_with_probe()
    result = CliRunner().invoke(probe_app, ["probe", "--help"], env={"SWISH_ENV": "nonsense"})
    assert result.exit_code == 0
    assert "Usage" in result.output


def test_help_asked_of_another_command_still_starts_this_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """`swish live -- status --help` runs `status --help` in the live copy, and needs its own settings."""
    monkeypatch.setattr(sys, "argv", ["swish", "probe", "--", "status", "--help"])
    probe_app, started = app_with_probe()
    result = CliRunner().invoke(probe_app, ["probe"])
    assert result.exit_code == 0 and len(started) == 1


# The database commands.


def test_the_db_commands_build_and_report_on_a_database(home: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0

    status = runner.invoke(app, ["db", "status"])
    assert status.exit_code == 0, status.output
    assert "none applied, 26 to apply" in status.output
    assert not (home / "data" / "test" / "db" / "swish.duckdb").exists()

    migrated = runner.invoke(app, ["db", "migrate"])
    assert migrated.exit_code == 0, migrated.output
    assert "applied  0001_create_schemas.sql" in migrated.output
    assert (home / "data" / "test" / "db" / "swish.duckdb").is_file()

    again = runner.invoke(app, ["db", "migrate"])
    assert again.exit_code == 0
    assert "Nothing to apply" in again.output

    status = runner.invoke(app, ["db", "status"])
    assert "applied      0001_create_schemas.sql" in status.output
    assert "to apply" not in status.output

    seeded = runner.invoke(app, ["db", "seed"])
    assert seeded.exit_code == 0, seeded.output
    # The books and the markets the odds collector asks for.
    assert "market.books" in seeded.output and "market.markets" in seeded.output
    # The list of known gaps, which the games collector reads from the same file.
    assert "ops.source_gaps" in seeded.output


def test_db_export_writes_the_tables_that_cant_be_rebuilt(home: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    exported = runner.invoke(app, ["db", "export"])
    assert exported.exit_code == 0, exported.output
    [folder] = (home / "data" / "test" / "exports").iterdir()
    count = len(list(folder.glob("*.parquet")))
    assert count > 0 and f"Exported {count} tables to {folder}." in exported.output


def test_db_view_shows_a_copy_and_removes_it_when_closed(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # DuckDB's ui extension is stood in for: a test must not download it or open a browser.
    for name in ("INSTALL_UI", "LOAD_UI", "START_UI"):
        monkeypatch.setattr(queries, name, "SELECT 1")
    view_file = home / "data" / "test" / "db" / "swish.view.duckdb"
    seen: list[bool] = []
    monkeypatch.setattr(db_cli, "_wait_until_closed", lambda: seen.append(view_file.is_file()))
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0

    viewed = runner.invoke(app, ["db", "view"])
    assert viewed.exit_code == 0, viewed.output
    assert "a copy of the test database" in viewed.output
    assert "http://localhost:4213" in viewed.output
    assert seen == [True]
    assert not view_file.exists()


def test_an_error_is_shown_as_its_message_with_no_traceback(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The data folders don't exist yet, so the database can't be created.
    monkeypatch.setattr(sys, "argv", ["swish", "db", "migrate"])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert "Run `swish doctor` to create it." in captured.err
    assert "Traceback" not in captured.err
