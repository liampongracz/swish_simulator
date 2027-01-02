"""The collectors' commands as the lanes run them: `collect timed --no-load` in the fetch lane, and
`collect load-logs --changed` in the react lane."""

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from typer.testing import CliRunner

from swish.archive import PendingError, queries
from swish.cli import app
from swish.collectors import cli, plans, pull_log
from swish.collectors.fetcher import Answer, NoAnswerError, Result
from swish.collectors.timed import TimedReport
from swish.common import JobReport, collecting_report
from swish.common.settings import load_settings
from swish.db import visit
from tests.collectors.helpers import SavedResponses, eastern, two_games_a_day
from tests.helpers import FakeClock, repo_paths

# These tests were written when every report of the day was collected, and most start before the
# first one the settings now name.
pytestmark = pytest.mark.usefixtures("reports_all_day", "no_reference_files")


@pytest.fixture
def friday(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[SavedResponses, FakeClock]:
    """Friday 13 November at 6:05 AM Eastern, with two games at 7 PM and the morning's daily run done."""
    responses, time = SavedResponses(), FakeClock(eastern(13, 6, 5))
    responses.schedule = two_games_a_day()
    monkeypatch.setattr(cli, "new_transport", lambda: responses)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    for command in (["doctor"], ["db", "migrate"], ["collect", "daily"]):
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 0, result.output
    responses.requests.clear()
    return responses, time


def run(*arguments: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["collect", *arguments])
    assert result.exit_code == code, result.output
    return result.output


def manifest_rows(home: Path) -> int:
    with visit(repo_paths(home)) as db:
        return len(db.execute(queries.KNOWN_FILES).fetchall())


def test_a_timed_run_that_does_not_load_never_opens_the_database(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = friday
    paths = repo_paths(home)
    before = manifest_rows(home)
    # Without its database file a visit would fail, so a run that passes never made one.
    database = paths.database_file.rename(paths.database_file.with_suffix(".away"))

    output = run("timed", "--no-load")

    assert "  injury report 11:00 AM      saved\n" in output
    assert transport.asked() == ["injury_report"]
    assert not paths.database_file.exists()
    database.rename(paths.database_file)
    assert manifest_rows(home) == before

    # The react lane's load then lists the file and brings the day's pulls up to date.
    output = run("load-logs", "--changed")
    assert output == (
        "1 new file added to the list of archive files.\n289 pulls brought up to date in the pull log.\n"
    )
    assert manifest_rows(home) == before + 1


def test_a_saved_file_that_cant_be_listed_fails_the_load_once_the_rest_is_loaded(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    paths = repo_paths(home)
    before = manifest_rows(home)
    run("timed", "--no-load")
    damaged = paths.archive_pending / "000000000000.meta.json"
    damaged.write_text("{ not json")

    result = CliRunner().invoke(app, ["collect", "load-logs", "--changed"])
    assert result.exit_code == 1
    assert isinstance(result.exception, PendingError)
    assert "000000000000.meta.json can't be read" in str(result.exception)
    # The injury report has its row, and the pull log is up to date.
    assert manifest_rows(home) == before + 1
    assert result.output == (
        "1 new file added to the list of archive files.\n289 pulls brought up to date in the pull log.\n"
    )


def test_the_changed_load_touches_only_the_days_whose_files_changed(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    _, time = friday
    paths = repo_paths(home)
    rules = load_settings(paths).collectors.daily
    # This is the first changed load, so it loads the one day there is.
    assert pull_log.load_changed(paths, rules, time.now()) == 289
    assert list(json.loads(paths.plans_loaded_file.read_text())) == ["2026-11-13"]

    # Nothing has changed since, so the next one writes nothing, and doesn't need the database.
    database = paths.database_file.rename(paths.database_file.with_suffix(".away"))
    assert pull_log.load_changed(paths, rules, time.now()) == 0
    database.rename(paths.database_file)
    assert run("load-logs", "--changed") == (
        "0 new files added to the list of archive files.\n0 pulls brought up to date in the pull log.\n"
    )

    # Saturday's daily run plans its own day and finishes Friday's, so both are loaded.
    time.time = eastern(14, 6, 5)
    run("daily")
    saturday = plans.read_plan(paths, date(2026, 11, 14))
    assert saturday is not None
    assert pull_log.load_changed(paths, rules, time.now()) == 289 + len(saturday.pulls)

    # A timed pull adds a line to Saturday's record of tries, and only Saturday is loaded again.
    run("timed", "--no-load")
    assert pull_log.load_changed(paths, rules, time.now()) == len(saturday.pulls)
    assert pull_log.load_changed(paths, rules, time.now()) == 0


def test_a_timed_run_tells_its_lane_what_it_saved_and_stays_quiet_when_nothing_was_due(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = friday
    with collecting_report() as report:
        run("timed", "--no-load")
    assert (report.rows, report.message, report.partial) == (1, "1 saved", False)

    # A minute later nothing is due, and the run says nothing, so the lane writes no line for it.
    time.advance(60)
    with collecting_report() as quiet:
        assert "0 pulls due now.\n" in run("timed", "--no-load")
    assert (quiet.rows, quiet.message) == (None, None)

    # A request that fails is told, and the command ends with an error for the lane to log.
    time.time = eastern(13, 9, 0)
    transport.instead["daily_lineups"] = [NoAnswerError("timed out")]
    with collecting_report() as failed:
        run("timed", "--no-load", code=1)
    assert failed.rows == 12 and failed.message is not None
    assert "12 saved" in failed.message and "1 failed" in failed.message


def test_a_report_that_is_not_up_yet_is_no_failure_in_the_lanes_log(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = friday
    transport.instead["injury_report"] = [Answer(403, b"Access Denied")]
    with collecting_report() as quiet:
        assert "1 pull due now.\n" in run("timed", "--no-load")
    assert (quiet.rows, quiet.message) == (None, None)
    assert len(transport.requests) == 1


def test_the_lane_hears_of_a_call_that_was_paid_for_and_turned_down() -> None:
    def told(*ended: tuple[Result, bool], charged: int = 0) -> JobReport:
        outcomes = [(None, SimpleNamespace(result=result, absent=absent)) for result, absent in ended]
        report = cast(TimedReport, SimpleNamespace(ended=outcomes, charged=charged))
        with collecting_report() as heard:
            cli._tell_the_lane(report, problems=0)
        return heard

    paid = told((Result.REJECTED, False), charged=3)
    assert (paid.rows, paid.message) == (0, "1 turned down, 3 credits")
    # A page that was turned down and cost nothing is in the pull log, and needs no line of its own.
    assert told((Result.REJECTED, False)).message is None
    # A report that isn't up yet is not counted beside what was saved either.
    assert told((Result.SAVED, False), (Result.FAILED, True)).message == "1 saved"


def test_the_load_tells_its_lane_what_it_loaded_and_stays_quiet_when_there_was_nothing(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    run("timed", "--no-load")
    with collecting_report() as loaded:
        run("load-logs", "--changed")
    assert (loaded.rows, loaded.message) == (290, "1 new file listed, 289 pulls brought up to date")
    with collecting_report() as quiet:
        run("load-logs", "--changed")
    assert (quiet.rows, quiet.message) == (None, None)


def test_the_daily_run_tells_its_lane_what_it_fetched_and_for_which_days(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = friday
    # Friday's run is done, so a second one has only the schedule to ask.
    with collecting_report() as again:
        run("daily")
    assert (again.rows, again.message) == (0, "for 2026-11-13")

    # On Saturday one file can't be fetched, and its host is then left alone for the rest of the run.
    # The run says so, and ends with an error for the lane.
    time.time = eastern(14, 6, 5)
    transport.instead["boxscorehustlev2"] = [NoAnswerError("timed out")] * 10
    with collecting_report() as saturday:
        run("daily", code=1)
    assert saturday.message == "124 saved, 1 failed, 3 not tried, for 2026-11-13 to 2026-11-14"
    assert saturday.rows == 124
