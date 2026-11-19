"""The swish collect commands: what a person types to fetch a schedule and a range of game dates."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import companion_files, queries
from swish.cli import app
from swish.collectors import cli
from swish.collectors.fetcher import Answer
from swish.common import SwishError
from swish.db import visit
from tests.collectors.helpers import WEEK_GAMES, SavedResponses, clock
from tests.helpers import FakeClock, repo_paths


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> SavedResponses:
    """Saved responses in place of the network, and a clock that never really waits."""
    responses, time = SavedResponses(), clock()
    monkeypatch.setattr(cli, "new_transport", lambda: responses)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    return responses


def run(*arguments: str, code: int = 0) -> str:
    """Run one collect command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, ["collect", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def files(home: Path) -> int:
    return len(list(companion_files(repo_paths(home))))


def manifest_rows(home: Path) -> int:
    with visit(repo_paths(home)) as db:
        return len(db.execute(queries.KNOWN_FILES).fetchall())


def test_the_schedule_command_saves_the_schedule_and_says_what_is_in_it(
    home: Path, transport: SavedResponses
) -> None:
    output = run("schedule")
    assert "Saved the 2026-27 schedule to " in output
    assert "nba_live/scheduleleaguev2/2026-27/2026-11-18/scheduleleaguev2_20261118T233000Z.json.gz" in output
    assert (
        "70 games listed. swish collects 69 of them (no preseason or All-Star games), and 54 are finished."
        in output
    )
    assert files(home) == 1

    again = run("schedule")
    assert "The 2026-27 schedule is the same as the copy saved Nov 18" in again
    assert "so nothing new was saved." in again
    assert files(home) == 1


def test_a_dry_run_of_the_schedule_fetches_nothing(home: Path, transport: SavedResponses) -> None:
    output = run("schedule", "--dry-run")
    assert "Would fetch the current season's schedule from cdn.nba.com: 1 request." in output
    assert "No schedule is saved yet." in output
    assert "Dry run: nothing was fetched." in output

    run("schedule")
    transport.requests.clear()
    output = run("schedule", "--season", "2025-26", "--dry-run")
    assert "Would fetch the 2025-26 schedule from stats.nba.com: 1 request." in output
    assert "saved now: 2026-27, fetched Nov 18" in output and "69 games" in output
    assert transport.requests == [] and files(home) == 1


def test_a_schedule_that_is_turned_down_or_cannot_be_fetched_ends_with_an_error(
    home: Path, transport: SavedResponses
) -> None:
    transport.schedule = b"<html>Access Denied</html>"
    output = run("schedule", code=1)
    assert "The schedule that came back was turned down: it is not valid JSON." in output
    assert "_rejected/nba_live/scheduleleaguev2/no-season/" in output

    transport.instead["scheduleleaguev2"] = [Answer(403, b"")] * 3
    output = run("schedule", "--season", "2025-26", code=1)
    assert output.count("  stats.nba.com answered 403. Trying again at 11:3") == 2
    assert "The schedule could not be fetched: stats.nba.com answered 403." in output
    assert "stats.nba.com failed several requests in a row, so swish is leaving it alone until " in output

    # The next command asks the host nothing, and says until when.
    transport.requests.clear()
    output = run("schedule", "--season", "2025-26", code=1)
    assert "swish is leaving it alone until Nov 19, 12:3" in output and transport.requests == []


def test_the_games_command_needs_a_schedule_and_real_dates(home: Path, transport: SavedResponses) -> None:
    assert "No schedule is saved yet. Run `swish collect schedule` first." in run(
        "games", "--from", "2026-11-09", code=1
    )
    assert '--from "9 Nov" is not a date. Write it like 2026-11-09.' in run(
        "games", "--from", "9 Nov", code=1
    )
    assert "--to 2026-11-08 is before --from 2026-11-09." in run(
        "games", "--from", "2026-11-09", "--to", "2026-11-08", code=1
    )
    assert transport.requests == []


def test_a_dry_run_of_the_games_prints_the_plan_and_fetches_nothing(
    home: Path, transport: SavedResponses
) -> None:
    run("schedule")
    transport.requests.clear()
    output = run("games", "--from", "2026-11-09", "--to", "2026-11-15", "--dry-run")

    assert "Schedule: 2026-27, fetched Nov 18" in output
    assert "2026-11-09 to 2026-11-15: 51 finished games, 408 files. 0 already saved, 408 to fetch." in output
    assert "51 from cdn.nba.com, 357 from stats.nba.com. That takes about 13 minutes." in output
    assert "2026-11-09   8 games   64 files to fetch" in output
    assert "2026-11-12   4 games   32 files to fetch" in output
    assert "Dry run: nothing was fetched." in output
    assert transport.requests == [] and files(home) == 1


def test_the_games_command_fetches_a_week_and_a_second_run_has_nothing_to_fetch(
    home: Path, transport: SavedResponses
) -> None:
    run("schedule")
    output = run("games", "--from", "2026-11-09", "--to", "2026-11-15")

    assert "[ 1/51] 2026-11-09 " in output and "  8 saved" in output
    assert output.count(" 8 saved\n") == WEEK_GAMES
    assert "408 files: 408 saved, 0 turned down, 0 failed, 0 not tried." in output
    assert files(home) == 1 + WEEK_GAMES * 8
    # Every file is in the database's list of files, ready for the parsers.
    assert manifest_rows(home) == 1 + WEEK_GAMES * 8

    transport.requests.clear()
    again = run("games", "--from", "2026-11-09", "--to", "2026-11-15")
    assert "408 files. 408 already saved, 0 to fetch." in again
    assert "Nothing to fetch." in again
    assert transport.requests == []


def test_games_still_to_be_played_are_left_out_and_said_so(home: Path, transport: SavedResponses) -> None:
    run("schedule")
    output = run("games", "--from", "2026-11-17", "--dry-run")
    assert "2026-11-17: 3 finished games, 24 files. 0 already saved, 24 to fetch." in output
    assert "2 games in these dates aren't finished in the saved schedule and are left out." in output

    output = run("games", "--from", "2026-10-03")
    assert "The saved schedules list no games for 2026-10-03." in output


def test_a_file_that_is_turned_down_is_named_and_the_command_says_to_run_again(
    home: Path, transport: SavedResponses
) -> None:
    run("schedule")
    transport.instead["boxscoreplayertrackv3"] = [Answer(200, b'{"boxScorePlayerTrack": null}')]
    output = run("games", "--from", "2026-11-12")

    assert "7 saved, 1 turned down" in output
    assert 'tracking box score: it has no "boxScorePlayerTrack" part' in output
    assert "32 files: 31 saved, 1 turned down, 0 failed, 0 not tried." in output
    assert "is fetched again by the next run" in output
    assert "Run the same command again to fetch what is missing." in output

    again = run("games", "--from", "2026-11-12")
    assert "31 already saved, 1 to fetch." in again
    assert "1 file: 1 saved, 0 turned down, 0 failed, 0 not tried." in again


def test_a_host_that_keeps_refusing_is_left_alone_and_the_command_ends_with_an_error(
    home: Path, transport: SavedResponses
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    transport.requests.clear()
    output = run("games", "--from", "2026-11-12", code=1)

    # Three refusals, then nothing more is asked of stats.nba.com. The live feed carries on.
    assert len(transport.asked("stats.nba.com")) == 3
    assert len(transport.asked("cdn.nba.com")) == 4
    assert "32 files: 4 saved, 0 turned down, 1 failed, 27 not tried." in output
    assert "stats.nba.com failed several requests in a row, so swish is leaving it alone until " in output
    assert "Run the same command again after that." in output
    # Only the file that failed is named. The ones that were never tried are counted.
    assert output.count("stats.nba.com answered 403\n") == 1 and "being left alone" not in output
    assert "1 saved, 7 not tried" in output


def test_the_clock_and_transport_a_command_really_uses() -> None:
    assert not isinstance(cli.new_clock(), FakeClock)
    assert type(cli.new_transport()).__name__ == "WebTransport"


def test_files_are_saved_even_when_the_database_is_not_ready(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses, time = SavedResponses(), clock()
    monkeypatch.setattr(cli, "new_transport", lambda: responses)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0

    output = run("schedule")
    assert "Saved the 2026-27 schedule to " in output
    assert "has no tables yet. Run `swish db migrate`. Then run `swish archive sync`." in output
    output = run("games", "--from", "2026-11-12")
    assert "32 files: 32 saved" in output and "Then run `swish archive sync`." in output
    assert files(home) == 33
