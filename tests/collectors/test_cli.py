"""The swish collect commands: what a person types to fetch a schedule, a range of dates or the day's plan."""

import os
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from typer.testing import CliRunner

from swish.archive import companion_files, queries
from swish.cli import app
from swish.collectors import Host, cli, gaps, host
from swish.collectors.fetcher import Answer, NoAnswerError, Request
from swish.collectors.gaps import Gaps
from swish.collectors.sources import schedule
from swish.common import Environment, Runtime, SwishError
from swish.common.settings import load_settings
from swish.db import visit
from tests.collectors.helpers import (
    ODDS_HOST,
    SETTINGS,
    WEEK_FILES,
    WEEK_GAMES,
    Awake,
    SavedResponses,
    a_deploy_holds,
    a_gap,
    blank_summary,
    clock,
    eastern,
    referee_page,
    short_live_feed,
    two_games_a_day,
)
from tests.collectors.test_watch import all_zero, no_away_players, stats_file
from tests.helpers import FAKE_KEY, FakeClock, repo_paths

# These tests were written when every report of the day was collected, and most start before the
# first one the settings now name.
pytestmark = pytest.mark.usefixtures("reports_all_day", "no_reference_files")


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
    # The list of known gaps has one file of that week: the matchup box score of OKC at POR.
    assert (
        "2026-11-09 to 2026-11-15: 51 finished games, 408 files. 0 already saved, 1 unavailable at the NBA, "
        "407 to fetch."
    ) in output
    assert "51 from cdn.nba.com, 356 from stats.nba.com. That takes about 13 minutes." in output
    assert "2026-11-09   8 games   64 files to fetch" in output
    assert "2026-11-10   6 games   47 files to fetch" in output
    assert "2026-11-12   4 games   32 files to fetch" in output
    assert "Dry run: nothing was fetched." in output
    assert transport.requests == [] and files(home) == 1


def test_the_games_command_fetches_a_week_and_a_second_run_has_nothing_to_fetch(
    home: Path, transport: SavedResponses
) -> None:
    run("schedule")
    output = run("games", "--from", "2026-11-09", "--to", "2026-11-15")

    assert "[ 1/51] 2026-11-09 " in output and "  8 saved" in output
    # One game has seven: the list of known gaps says the NBA doesn't have its matchup box score.
    assert output.count(" 8 saved\n") == WEEK_GAMES - 1 and "2026-11-10 OKC at POR  7 saved\n" in output
    assert "407 files: 407 saved, 0 turned down, 0 failed, 0 not tried." in output
    assert files(home) == 1 + WEEK_FILES
    # Every file is in the database's list of files, ready for the parsers.
    assert manifest_rows(home) == 1 + WEEK_FILES

    transport.requests.clear()
    again = run("games", "--from", "2026-11-09", "--to", "2026-11-15")
    assert "408 files. 407 already saved, 1 unavailable at the NBA, 0 to fetch." in again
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


# The four games of 12 November 2026 in the saved schedule.
THURSDAY_GAMES = ("0022600227", "0022600228", "0022600229", "0022600230")


def test_a_file_the_nba_does_not_have_is_counted_apart_and_never_asked_for(
    home: Path, transport: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = THURSDAY_GAMES[:2]
    known = Gaps((a_gap(first, "boxscorematchupsv3"), a_gap(second, "boxscoresummaryv3")))
    monkeypatch.setattr(gaps, "load", lambda paths: known)
    run("schedule")
    transport.requests.clear()

    # The summary's place is taken by the live box score. Nothing takes the matchup box score's.
    output = run("games", "--from", "2026-11-12")
    assert (
        "2026-11-12: 4 finished games, 33 files. 0 already saved, 2 unavailable at the NBA, 31 to fetch."
        in (output)
    )
    assert "31 files: 31 saved, 0 turned down, 0 failed, 0 not tried." in output
    assert transport.asked().count("boxscore") == 1
    assert transport.asked().count("boxscorematchupsv3") == 3
    assert transport.asked().count("boxscoresummaryv3") == 3

    transport.requests.clear()
    again = run("games", "--from", "2026-11-12")
    assert "33 files. 31 already saved, 2 unavailable at the NBA, 0 to fetch." in again
    assert "Nothing to fetch." in again and transport.requests == []


def test_a_blank_summary_is_turned_down_and_the_next_run_fetches_the_live_box_score(
    home: Path, transport: SavedResponses
) -> None:
    game = THURSDAY_GAMES[0]
    transport.for_game["boxscoresummaryv3", game] = blank_summary(game)
    run("schedule")
    output = run("games", "--from", "2026-11-12")
    assert f"summary box score: it is for game None, not {game}" in output
    assert "32 files: 31 saved, 1 turned down, 0 failed, 0 not tried." in output

    # A stand-in that is turned down is named like any other file, and is fetched by the next run.
    transport.for_game["boxscore", game] = b'{"game": null}'
    again = run("games", "--from", "2026-11-12")
    assert "2026-11-12: 4 finished games, 33 files. 31 already saved, 2 to fetch." in again
    assert "2 turned down" in again and 'live box score: it has no "game" part' in again

    del transport.for_game["boxscore", game]
    again = run("games", "--from", "2026-11-12")
    assert "1 saved, 1 turned down" in again
    assert "2 files: 1 saved, 1 turned down, 0 failed, 0 not tried." in again
    assert len(list((repo_paths(home).archive / "nba_live" / "boxscore").rglob("*.json.gz"))) == 1
    assert "33 files. 32 already saved, 1 to fetch." in run("games", "--from", "2026-11-12")


def test_the_audit_command_reports_what_is_new_and_ends_with_an_error_until_it_is_listed(
    home: Path, transport: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "No schedule is saved yet. Run `swish collect schedule` first." in run(
        "audit", "--from", "2026-11-12", code=1
    )
    monkeypatch.setattr(gaps, "load", lambda paths: Gaps())
    first, second, third, fourth = THURSDAY_GAMES
    # The saved box score ends 106 to 111. One live feed ends a point short of it.
    for game in (second, third, fourth):
        transport.for_game["playbyplay", game] = short_live_feed(game, 106, 111)
    transport.for_game["playbyplay", first] = short_live_feed(first, 105, 111)
    run("schedule")
    run("games", "--from", "2026-11-12")
    transport.requests.clear()

    output = run("audit", "--from", "2026-11-12", code=1)
    assert "2026-11-12: 4 finished games, 32 files read." in output
    assert "New, 1:" in output
    assert f"{first}  live play-by-play: it ends at 105 to 111, and the box score has 106 to 111" in output
    assert "database/seeds/ops.source_gaps.csv and run `swish db seed`." in output
    assert "--to 2026-11-11 is before --from 2026-11-12." in run(
        "audit", "--from", "2026-11-12", "--to", "2026-11-11", code=1
    )

    # Listed, it is known, and the audit ends without an error. --all shows it.
    known = Gaps((a_gap(first, "playbyplay", "flawed", source="nba_live"),))
    monkeypatch.setattr(gaps, "load", lambda paths: known)
    output = run("audit", "--from", "2026-11-12")
    assert "Known, 1: each has a row in " in output and "Nothing new." in output
    assert "live play-by-play" not in output
    assert "live play-by-play: it ends at 105 to 111" in run("audit", "--from", "2026-11-12", "--all")

    # A row that no longer holds is named, and that is an error too.
    stale = Gaps((*known.rows, a_gap(second, "boxscorematchupsv3")))
    monkeypatch.setattr(gaps, "load", lambda paths: stale)
    output = run("audit", "--from", "2026-11-12", "--to", "2026-11-13", code=1)
    assert "Rows of the list that no longer hold, 1:" in output
    assert (
        f"2026-11-09 AWY at HOM {second}  matchup box score: it is listed as unavailable, and the archive "
        "now holds a good copy" in output
    )
    assert transport.requests == []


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


@pytest.fixture
def slow_clock(monkeypatch: pytest.MonkeyPatch, transport: SavedResponses) -> FakeClock:
    """The clock the commands use, to see the pauses they asked for."""
    time = clock()
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    return time


def test_a_run_that_keeps_going_asks_again_ten_minutes_after_a_block(
    home: Path, transport: SavedResponses, slow_clock: FakeClock
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    transport.requests.clear()
    output = run("games", "--from", "2026-11-12", "--keep-going")

    # The run doesn't end at the block. It waits ten minutes and half a minute, then fetches the rest.
    assert "stats.nba.com stopped answering at " in output and ", after 4 files saved in " in output
    assert "Asking again at " in output and "still blocked" not in output
    assert "Run the same command again after that." not in output
    assert max(slow_clock.slept) == pytest.approx(600 + 30, abs=5)
    assert "32 files. 4 already saved, 28 to fetch." in output
    assert "28 files: 28 saved, 0 turned down, 0 failed, 0 not tried." in output
    assert files(home) == 1 + 32
    # The pace after the block is the host's own.
    after = slow_clock.slept[slow_clock.slept.index(max(slow_clock.slept)) + 1 :]
    assert after and max(after) <= 2


def test_a_host_still_blocked_when_asked_again_gets_a_longer_wait(
    home: Path, transport: SavedResponses, slow_clock: FakeClock
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")] * 2
    output = run("games", "--from", "2026-11-12", "--keep-going")

    # The first try after ten minutes finds it blocked, so the next one waits twenty.
    long_waits = [pause for pause in slow_clock.slept if pause > 60]
    assert long_waits == [pytest.approx(630, abs=5), pytest.approx(1230, abs=5)]
    assert ", after 0 files saved in " in output
    assert output.count("The last try found it still blocked, so this wait is longer.") == 1
    assert "0 failed, 0 not tried." in output and files(home) == 1 + 32


def test_only_the_run_that_keeps_going_asks_a_blocked_host_again_within_the_hour(
    home: Path, transport: SavedResponses, slow_clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")] * 2
    # What the live lanes are told at each of the run's long waits: how much longer to stay away.
    told: list[float] = []

    def sleep(seconds: float) -> None:
        if seconds > 60:
            until = lane().ready_at()
            assert until is not None
            told.append((until - slow_clock.now()).total_seconds())
        FakeClock.sleep(slow_clock, seconds)

    def lane() -> Host:
        return host(repo_paths(home), SETTINGS, "stats.nba.com", slow_clock)

    monkeypatch.setattr(slow_clock, "sleep", sleep)
    run("games", "--from", "2026-11-12", "--keep-going")
    # The run waited ten minutes and then twenty. The others were to stay away for an hour each time.
    assert told == [pytest.approx(3600, abs=5)] * 2
    # And once the host let the run's files through, it was free again for everybody.
    assert lane().state().stopped_until is None


def test_a_run_that_keeps_going_waits_out_a_stop_another_program_made(
    home: Path, transport: SavedResponses, slow_clock: FakeClock
) -> None:
    run("schedule")
    lane = host(repo_paths(home), SETTINGS, "stats.nba.com", slow_clock)
    for _ in range(3):
        lane.failed()
    output = run("games", "--from", "2026-11-12", "--keep-going")
    assert max(slow_clock.slept) == pytest.approx(3600 + 30, abs=15)
    assert "28 files: 28 saved" in output and files(home) == 1 + 32


def test_a_run_that_keeps_going_fetches_what_a_stop_left_though_it_ended_during_the_round(
    home: Path, transport: SavedResponses, slow_clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    get = transport.get

    def slow(request: Request, timeout_seconds: float) -> Answer:
        # The last file of the other host takes longer than the hour of the stop.
        if request.host == "cdn.nba.com" and len(transport.asked("cdn.nba.com")) == 3:
            slow_clock.advance(3700)
        return get(request, timeout_seconds)

    monkeypatch.setattr(transport, "get", slow)
    output = run("games", "--from", "2026-11-12", "--keep-going")
    assert "stats.nba.com stopped answering at " in output and " not tried.\n" in output
    assert files(home) == 1 + 32


def test_ctrl_c_while_game_files_are_fetched_keeps_what_was_saved_and_lets_the_mac_sleep(
    home: Path, transport: SavedResponses, slow_clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("schedule")
    awake = Awake()
    monkeypatch.setattr(cli, "keep_awake", lambda: awake)
    get = transport.get

    def stopped(request: Request, timeout_seconds: float) -> Answer:
        if files(home) == 1 + 5:
            raise KeyboardInterrupt
        return get(request, timeout_seconds)

    with monkeypatch.context() as patched:
        patched.setattr(transport, "get", stopped)
        output = run("games", "--from", "2026-11-12", "--keep-going", code=130)
    assert "Stopped. What was fetched is saved. Run the same command again to carry on.\n" in output
    assert awake.ended and manifest_rows(home) == 1 + 5
    assert "32 files. 5 already saved, 27 to fetch." in run("games", "--from", "2026-11-12")


def test_a_run_that_waits_out_a_block_makes_way_for_a_deploy(
    home: Path, transport: SavedResponses, slow_clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    awake, began = Awake(), slow_clock.now()
    monkeypatch.setattr(cli, "keep_awake", lambda: awake)
    a_deploy_holds(monkeypatch, lambda: slow_clock.now() - began > timedelta(minutes=5))
    output = run("games", "--from", "2026-11-12", "--keep-going", code=1)
    assert "Asking again at " in output
    assert "A deploy is waiting to move the live copy, so this run ended early. What was fetched is" in output
    assert slow_clock.now() - began < timedelta(minutes=5, seconds=20)
    assert awake.ended and manifest_rows(home) == files(home)


def test_a_run_that_does_not_keep_going_ends_at_a_block_without_waiting(
    home: Path, transport: SavedResponses, slow_clock: FakeClock
) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    output = run("games", "--from", "2026-11-12", code=1)

    assert "stats.nba.com failed several requests in a row, so swish is leaving it alone until " in output
    assert "Run the same command again after that." in output
    assert max(slow_clock.slept) < 60 and "Asking again" not in output


def test_a_gap_paces_this_run_only(home: Path, transport: SavedResponses, slow_clock: FakeClock) -> None:
    run("schedule")
    output = run("games", "--from", "2026-11-12", "--gap", "10")

    assert "32 files: 32 saved" in output
    # Each request to stats.nba.com after the first waits at least 10 seconds. The live feed's requests
    # fall in between, so they wait less.
    assert (
        len([pause for pause in slow_clock.slept if pause >= 10]) >= len(transport.asked("stats.nba.com")) - 1
    )
    assert max(slow_clock.slept) <= 12
    # The settings file is unchanged, so every other program keeps its own pace.
    assert "min_gap_seconds = 1.0" in (repo_paths(home).config_dir / "collectors.toml").read_text()


def test_a_game_none_of_whose_files_were_tried_gets_no_line(home: Path, transport: SavedResponses) -> None:
    run("schedule")
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3", "liveplaybyplay"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")] * 3
    output = run("games", "--from", "2026-11-09", "--to", "2026-11-15", code=1)

    assert "not tried." in output
    assert " 8 not tried\n" not in output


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


@pytest.fixture
def mornings(monkeypatch: pytest.MonkeyPatch) -> tuple[SavedResponses, FakeClock]:
    """A schedule with two games a date, and a clock at five past six on Thursday morning, Eastern."""
    responses, time = SavedResponses(), FakeClock(eastern(12, 6, 5))
    responses.schedule = two_games_a_day()
    monkeypatch.setattr(cli, "new_transport", lambda: responses)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    return responses, time


def test_the_daily_command_fetches_the_days_plan_and_a_second_run_fetches_nothing(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = mornings
    output = run("daily")

    assert "Schedule: fetched Nov 12, " in output
    assert "Collecting day 2026-11-12, the first day with a plan." in output
    assert "  2026-11-12    33 pulls: 1 done, 32 pending. 32 to fetch." in output
    assert "      last night's games, played 2026-11-11: 2 games, 16 files to fetch" in output
    assert "      second pulls, played 2026-11-10: 2 games, 16 files to fetch" in output
    # One line for each game once its files have ended, as `collect games` prints.
    assert "[1/4] 2026-11-10 MIL at NYK  8 saved  second pull\n" in output
    assert "[2/4] 2026-11-10 BOS at PHI  8 saved  second pull\n" in output
    assert "[3/4] 2026-11-11 WAS at IND  8 saved\n" in output
    assert "[4/4] 2026-11-11 CLE at NYK  8 saved\n" in output
    assert "32 pulls to fetch: 4 from cdn.nba.com, 28 from stats.nba.com. That takes about " in output
    assert "32 pulls: 32 saved, 0 turned down, 0 failed, 0 not tried." in output
    # The pulls made at a set minute are in the plan, and are the timed run's to fetch.
    assert "      256 timed pulls through the day are left to `swish collect timed`" in output
    assert "  2026-11-12  done but for the timed pulls: 33 done" in output
    # The files are in the database's list of files, and the pulls in its pull log.
    assert files(home) == 33 and manifest_rows(home) == 33
    assert "289 pulls in the pull log: 33 done, 256 pending." in run("load-logs")

    transport.requests.clear()
    again = run("daily")
    assert "Schedule: unchanged since Nov 12, " in again
    assert "Collecting day 2026-11-12, the first day with a plan." in again
    assert "  2026-11-12    33 pulls: 33 done. 0 to fetch." in again and "Nothing to fetch." in again
    assert transport.asked() == ["scheduleleaguev2"]


def test_after_a_gap_the_daily_command_says_where_it_starts_and_a_dry_run_only_prints(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = mornings
    assert "No schedule is saved yet. Run `swish collect schedule` first." in run(
        "daily", "--dry-run", code=1
    )
    run("daily")
    time.advance(2 * 86400)
    transport.requests.clear()

    output = run("daily", "--dry-run")
    assert "Collecting day 2026-11-14. Starting from 2026-11-12, the first day that isn't complete." in output
    # Nothing ran on Thursday or Friday. Their injury reports can still be fetched, and their polls can't.
    assert "  2026-11-12   289 pulls: 33 done, 96 pending, 160 missed. 96 to fetch." in output
    assert "  2026-11-13   289 pulls: 128 pending, 161 missed. 128 to fetch." in output
    assert "      injury reports that were not fetched on the day: 96 to fetch" in output
    assert "  2026-11-14    33 pulls: 33 pending. 17 to fetch." in output
    assert (
        "241 pulls to fetch: 192 from ak-static.cms.nba.com, 7 from cdn.nba.com, 42 from stats.nba.com."
        in output
    )
    assert "Dry run: nothing was fetched and no plan was written." in output
    assert transport.requests == [] and files(home) == 33
    assert "2026-11-13 has no plan. Plans run from 2026-11-12 to 2026-11-12." in run(
        "plan", "--date", "2026-11-13"
    )

    output = run("daily")
    # Thursday's games are Friday's first pulls and Saturday's second pulls, and are fetched once.
    assert (
        "      second pulls, played 2026-11-12: 2 games, 0 files to fetch, 16 more fetched for an earlier day"
        in output
    )
    assert "[1/6] 2026-11-11 WAS at IND  8 saved  second pull\n" in output
    assert "[6/6] 2026-11-13 " in output
    assert "240 pulls: 240 saved, 0 turned down, 0 failed, 0 not tried." in output
    assert "  2026-11-12  complete: 129 done, 160 missed" in output
    assert "  2026-11-13  complete: 128 done, 161 missed" in output
    assert "  2026-11-14  done but for the timed pulls: 33 done" in output

    # A day's missed polls are counted by kind, and listed one by one only when asked.
    output = run("plan", "--date", "2026-11-13")
    assert "  289 pulls: 128 done, 161 missed. The day is complete." in output
    assert "    injury reports    96: 96 done\n" in output
    assert "    lineups file     149: 149 missed\n" in output
    assert "    referee page      11: 11 missed\n" in output
    assert "  The 160 missed timed pulls are counted above. --all lists each one." in output
    assert "missed       lineups file" not in output
    assert run("plan", "--date", "2026-11-13", "--all").count("missed       lineups file ") == 149


def test_the_daily_command_takes_a_day_to_start_from_and_turns_down_a_bad_one(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = mornings
    assert "2026-11-13 hasn't started yet. The collecting day is 2026-11-12." in run(
        "daily", "--from", "2026-11-13", code=1
    )
    assert '--from "yesterday" is not a date. Write it like 2026-11-09.' in run(
        "daily", "--from", "yesterday", code=1
    )
    assert transport.requests == []

    output = run("daily", "--from", "2026-11-11")
    assert "Collecting day 2026-11-12. Starting from 2026-11-11, as asked." in output
    assert "  2026-11-11  complete: 128 done, 161 missed" in output
    assert "  2026-11-12  done but for the timed pulls: 33 done" in output


def test_the_plan_command_shows_what_is_open_and_everything_when_asked(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = mornings
    assert "2026-11-12 has no plan. No day has a plan yet. `swish collect daily` writes them." in run("plan")
    transport.instead["boxscoreplayertrackv3"] = [Answer(200, b'{"boxScorePlayerTrack": null}')]
    output = run("daily")
    assert "[1/4] 2026-11-10 MIL at NYK  7 saved, 1 turned down  second pull\n" in output
    assert '      tracking box score: it has no "boxScorePlayerTrack" part\n' in output
    assert "32 pulls: 31 saved, 1 turned down, 0 failed, 0 not tried." in output
    assert "  2026-11-12  still open: 32 done, 1 failed" in output

    transport.requests.clear()
    output = run("plan")
    assert "Plan for 2026-11-12, the collecting day that starts Nov 12, " in output
    assert "  289 pulls: 32 done, 1 pending, 255 to come, 1 failed. The day is open." in output
    assert "    game files        32: 31 done, 1 failed\n" in output
    # The timed pulls that aren't due yet are counted and not listed.
    assert "    lineups file     149: 149 to come\n" in output and "  to come  " not in output
    # Only the pull that is still open is listed, with why and when it is tried next.
    listed = [line for line in output.splitlines() if "  failed  " in line or "  done  " in line]
    assert len(listed) == 1
    assert "failed       MIL at NYK 2026-11-10 boxscoreplayertrackv3 (second pull)  1 try: " in listed[0]
    assert 'it has no "boxScorePlayerTrack" part. Next try Nov 12, ' in listed[0]

    everything = run("plan", "--all")
    assert everything.count("  done  ") == 32 and "done         schedule  1 try\n" in everything
    assert "done         WAS at IND 2026-11-11 playbyplay  1 try" in everything
    assert transport.requests == []

    # Before the hour is up, the daily run says the file is waiting.
    assert "second pulls, played 2026-11-10: 2 games, 0 files to fetch, 1 waiting to be tried again" in run(
        "daily"
    )

    # An hour later the daily run fetches it, and the day is complete.
    time.advance(3700)
    assert "1 pull: 1 saved, 0 turned down, 0 failed, 0 not tried." in run("daily")
    assert "    game files        32: 32 done\n" in run("plan", "--date", "2026-11-12")
    assert '--date "12/11" is not a date.' in run("plan", "--date", "12/11", code=1)


def test_the_daily_command_ends_with_an_error_when_a_host_is_left_alone(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = mornings
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    output = run("daily", code=1)

    assert "32 pulls: 4 saved, 0 turned down, 1 failed, 27 not tried." in output
    assert "  2026-11-12  still open: 5 done, 27 pending, 1 failed" in output
    assert "stats.nba.com failed several requests in a row, so swish is leaving it alone until " in output
    assert "5 done, 283 pending, 1 failed." in run("load-logs")


def test_the_daily_command_carries_on_with_the_last_schedule_and_ends_with_an_error(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = mornings
    run("daily")
    time.advance(86400)
    transport.instead["scheduleleaguev2"] = [Answer(200, b"<html>Access Denied</html>")]
    output = run("daily", code=1)

    assert (
        "The schedule that came back was turned down: it is not valid JSON. The last saved copy is used."
        in output
    )
    # Thursday's injury reports are caught up along with Friday's game files.
    assert "128 pulls: 128 saved, 0 turned down, 0 failed, 0 not tried." in output
    assert "  2026-11-13  still open: 32 done, 1 failed" in output
    # Without today's schedule the plan may be short of pulls, so the day is not called complete.
    assert (
        "  289 pulls: 32 done, 1 pending, 255 to come, 1 failed. "
        "The day is not settled: a later run may add pulls." in run("plan")
    )

    time.advance(3700)
    output = run("daily")
    assert "Schedule: fetched Nov 13, " in output
    assert "  2026-11-13  done but for the timed pulls: 33 done" in output
    assert "Collecting day 2026-11-13. Every day before it is complete." in output


def test_plans_and_files_are_saved_even_when_the_database_is_not_ready(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses, time = SavedResponses(), FakeClock(eastern(12, 6, 5))
    responses.schedule = two_games_a_day()
    monkeypatch.setattr(cli, "new_transport", lambda: responses)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0

    output = run("daily")
    assert "32 pulls: 32 saved" in output
    assert "  2026-11-12  done but for the timed pulls: 33 done" in output
    assert "The files and plans are saved, and the database's logs are still to load: " in output
    assert "Run `swish db migrate`. Then run `swish collect load-logs`." in output
    assert files(home) == 33

    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    output = run("load-logs")
    assert "33 new files added to the list of archive files." in output
    assert "289 pulls in the pull log: 33 done, 256 pending." in output
    assert "0 new files added" in run("load-logs")


# The timed run.


@pytest.fixture
def friday(monkeypatch: pytest.MonkeyPatch) -> tuple[SavedResponses, FakeClock]:
    """Friday 13 November at 6:05 AM Eastern, with two games that tip off at 7 PM. Times print in UTC."""
    responses, time = SavedResponses(), FakeClock(eastern(13, 6, 5))
    responses.schedule = two_games_a_day()
    monkeypatch.setattr(cli, "new_transport", lambda: responses)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    return responses, time


PLAN_LINE = (
    "Collecting day 2026-11-13. Timed pulls: 96 of the injury reports, 11 of the referee page, "
    "149 of the lineups file.\n"
)


def test_the_timed_command_fetches_what_is_due_and_says_when_the_next_pull_is(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = friday
    run("daily")
    transport.requests.clear()

    output = run("timed", "--dry-run")
    assert PLAN_LINE in output and "1 pull due now.\n  injury report 11:00 AM\n" in output
    assert "Dry run: nothing was fetched and no plan was written." in output
    assert transport.requests == []

    output = run("timed")
    assert PLAN_LINE in output and "1 pull due now.\n" in output
    assert "  injury report 11:00 AM      saved\n" in output
    assert "  injury reports    96: 1 done, 95 to come\n" in output
    assert "  lineups file     149: 149 to come\n" in output
    assert "  referee page      11: 11 to come\n" in output
    assert "The next pull is due at 11:16 AM." in output
    assert transport.asked() == ["injury_report"]
    # The report is in the database's list of files, and its pull in the pull log.
    assert manifest_rows(home) == 34
    assert "289 pulls in the pull log: 34 done, 255 pending." in run("load-logs")

    assert "0 pulls due now.\n" in run("timed")
    assert "    injury reports    96: 1 done, 95 to come\n" in run("plan")


def test_the_timed_command_says_what_was_turned_down_not_there_or_left(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = friday
    run("daily")
    time.time = eastern(13, 8, 46)
    transport.pages["referee_assignments"] = referee_page("November 12, 2026")
    transport.instead["injury_report"] = [Answer(403, b"")]

    output = run("timed")
    assert "13 pulls due now.\n" in output
    assert (
        "referee page 1:45 PM        turned down: it doesn't show November 13, 2026, so the day's "
        "assignments aren't posted. Next try 1:56 PM\n" in output
    )
    # The 6:00 report isn't there nearly three hours after its time, so it never was issued.
    assert "injury report 11:00 AM      not there, and it is now marked unavailable\n" in output
    assert output.count("      saved\n") == 11
    assert "  injury reports    96: 11 done, 84 to come, 1 unavailable\n" in output
    assert "  referee page      11: 10 to come, 1 failed\n" in output

    # A minute later the referee page's host can't be asked yet, and nothing else is due.
    time.advance(60)
    transport.requests.clear()
    assert "0 pulls due now.\n" in run("timed")
    assert transport.requests == []
    output = run("plan")
    assert (
        "unavailable  injury report 11:00 AM  1 try: ak-static.cms.nba.com has no such file (403)" in output
    )
    assert "failed       referee page 1:45 PM  1 try: it doesn't show November 13, 2026" in output


def test_the_timed_command_ends_with_an_error_when_a_request_fails(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = friday
    run("daily")
    time.time = eastern(13, 9, 0)
    transport.instead["daily_lineups"] = [NoAnswerError("timed out")]
    output = run("timed", code=1)

    assert "lineups file 2:00 PM        failed: timed out. A later run tries it again\n" in output
    assert "  lineups file     149: 148 to come, 1 failed\n" in output

    # The next run makes the poll good. The referee page was asked a moment ago, so it is left.
    transport.pages["referee_assignments"] = referee_page("November 12, 2026")
    output = run("timed")
    assert "lineups file 2:00 PM        saved\n" in output


def test_the_timed_command_works_before_the_days_daily_run_and_on_a_day_without_games(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    _, time = friday
    # No schedule is saved yet, so the day's games aren't known. The injury reports still are.
    output = run("timed")
    assert "Collecting day 2026-11-13. Timed pulls: 96 of the injury reports.\n" in output
    assert "injury report 11:00 AM      saved\n" in output
    # The daily run adds the polls once it has the schedule.
    assert "      256 timed pulls through the day are left to `swish collect timed`" in run("daily")
    assert PLAN_LINE in run("timed")

    time.time = eastern(16, 6, 5)
    output = run("timed")
    assert "Collecting day 2026-11-16. Timed pulls: 96 of the injury reports.\n" in output


def test_a_watch_runs_until_just_after_the_last_tip_and_sums_up_the_day(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = friday
    run("daily")
    assert "--watch and --dry-run can't be used together." in run("timed", "--watch", "--dry-run", code=1)
    transport.requests.clear()

    output = run("timed", "--watch")
    assert PLAN_LINE in output
    assert "Watching until 12:05 AM, just after the last game tips off. Ctrl-C stops it sooner.\n" in output
    assert "kept awake" not in output
    # One line for each pull as it ends, with the time it was made.
    assert "  11:05 AM  injury report 11:00 AM      saved\n" in output
    assert "  1:45 PM  referee page 1:45 PM        saved\n" in output
    assert "  2:00 PM  lineups file 2:00 PM        saved\n" in output
    assert "  2:05 PM  lineups file 2:05 PM        unchanged\n" in output
    assert "  11:45 PM  lineups file 11:45 PM       unchanged\n" in output
    assert output.count("lineups file ") == 149 + 1 and output.count("referee page ") == 11 + 1
    assert "The watch is over.\n" in output
    assert "  injury reports    96: 53 done, 43 to come\n" in output
    assert "  lineups file     149: 1 done, 148 unchanged\n" in output
    assert "  referee page      11: 1 done, 10 unchanged\n" in output
    assert (
        "The 43 injury reports still to come can be fetched by running this again, or are caught up by "
        "tomorrow's `swish collect daily`." in output
    )
    assert time.now() >= eastern(13, 19, 5)
    # Everything it fetched is in the database's logs.
    assert "289 pulls in the pull log: 88 done, 158 unchanged, 43 pending." in run("load-logs")
    assert "  289 pulls: 88 done, 158 unchanged, 43 to come. The day is open." in run("plan")


def test_a_watch_keeps_the_mac_awake_and_lets_go_when_it_ends(
    home: Path, friday: tuple[SavedResponses, FakeClock], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, time = friday
    run("daily")
    time.time = eastern(13, 18, 58)

    awake = Awake()
    monkeypatch.setattr(cli, "keep_awake", lambda: awake)
    output = run("timed", "--watch")
    assert "The Mac is kept awake while this runs, as long as its lid stays open." in output
    assert "The watch is over." in output and awake.ended


def test_keeping_awake_uses_caffeinate_where_there_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[list[str]] = []

    def start(arguments: list[str]) -> object:
        started.append(arguments)
        return "process"

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(subprocess, "Popen", start)
    assert cli.keep_awake() is None and started == []

    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    assert cli.keep_awake() is not None
    # It stops idle sleep, and lasts only as long as this program does.
    assert started == [["/usr/bin/caffeinate", "-i", "-s", "-w", str(os.getpid())]]


def test_a_watch_stopped_with_ctrl_c_says_what_is_still_to_come(
    home: Path, friday: tuple[SavedResponses, FakeClock], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, time = friday
    run("daily")

    def sleep(seconds: float) -> None:
        # Ctrl-C arrives while the watch is asleep, at noon.
        if time.now() >= eastern(13, 12, 0):
            raise KeyboardInterrupt
        time.slept.append(seconds)
        time.advance(seconds)

    monkeypatch.setattr(time, "sleep", sleep)
    output = run("timed", "--watch", code=130)
    assert "Stopped.\n" in output and "The watch is over." not in output
    assert "  lineups file     149: 1 done, 36 unchanged, 112 to come\n" in output
    assert "pulls are still to come. Run this again to carry on." in output
    # What it fetched before it was stopped is in the pull log.
    assert " pulls in the pull log: " in run("load-logs")


def test_a_watch_makes_way_for_a_deploy(
    home: Path, friday: tuple[SavedResponses, FakeClock], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, time = friday
    run("daily")
    awake = Awake()
    monkeypatch.setattr(cli, "keep_awake", lambda: awake)
    a_deploy_holds(monkeypatch, lambda: time.now() >= eastern(13, 7, 20))
    output = run("timed", "--watch", code=1)
    assert "A deploy is waiting to move the live copy, so this run ended early.\n" in output
    assert "pulls are still to come. Run this again to carry on." in output
    assert "The watch is over." not in output and awake.ended
    # It was asleep until the next report at the time, and didn't sleep on.
    assert time.now() - eastern(13, 7, 20) < timedelta(seconds=20)


# Odds, which cost credits.

LEFT_OUT = (
    "Odds are left out, because this is the dev copy and --spend wasn't given. With it, the rest of today's "
    "would be 43 game-line calls for 129 credits and 6 prop calls for up to 102 credits.\n"
)


def odds_asked(transport: SavedResponses) -> list[str]:
    return transport.asked(ODDS_HOST)


@pytest.fixture
def with_key(home: Path, friday: tuple[SavedResponses, FakeClock]) -> tuple[SavedResponses, FakeClock]:
    """Friday morning, with a key for The Odds API in the settings file outside the repository."""
    transport, time = friday
    transport.odds.clock = time
    file = repo_paths(home).settings_file
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f'[odds_api]\nkey = "{FAKE_KEY}"\n')
    return friday


def test_without_spend_the_dev_copy_leaves_odds_out_and_says_what_they_would_cost(
    home: Path, with_key: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = with_key
    assert LEFT_OUT in run("daily")
    time.time = eastern(13, 9)
    output = run("timed", "--dry-run")
    assert LEFT_OUT in output and "game odds" not in output
    output = run("timed")
    assert "game odds" not in output and "Credits:" not in output
    assert odds_asked(transport) == []
    assert "No odds call has been made from this copy yet" in run("credits")
    assert "2026-11-13 has no odds pulls in its plan." in run("credits")


def test_spending_needs_a_key_and_says_where_it_goes(
    home: Path, friday: tuple[SavedResponses, FakeClock]
) -> None:
    transport, _ = friday
    for command in ("daily", "timed"):
        output = run(command, "--spend", code=1)
        assert "settings/config.toml has no key for The Odds API. Add it there under [odds_api]" in output
    assert transport.requests == []


def test_only_the_live_copy_spends_without_being_told_to(
    home: Path, with_key: tuple[SavedResponses, FakeClock]
) -> None:
    def runtime(environment: Environment) -> Runtime:
        # Only what the choice reads: the environment, the settings and where the settings file is.
        paths = repo_paths(home)
        stand_in = SimpleNamespace(environment=environment, settings=load_settings(paths), paths=paths)
        return cast(Runtime, stand_in)

    assert cli._odds_rules(runtime(Environment.DEV), spend=False) is None
    assert cli._odds_rules(runtime(Environment.TEST), spend=False) is None
    assert cli._odds_rules(runtime(Environment.DEV), spend=True) is not None
    assert cli._odds_rules(runtime(Environment.LIVE), spend=False) is not None


def test_the_timed_command_fetches_odds_with_spend_and_counts_the_credits(
    home: Path, with_key: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = with_key
    output = run("daily", "--spend")
    assert "      301 timed pulls through the day are left to `swish collect timed`" in output
    assert "Odds are left out" not in output and odds_asked(transport) == []
    time.time = eastern(13, 9)

    output = run("timed", "--dry-run", "--spend")
    assert "41 of the game odds, 4 of the player props.\n" in output
    assert "  game odds 2:00 PM, up to 3 credits\n" in output
    assert "The odds pulls due now cost up to 3 credits.\n" in output
    assert (
        "Odds are on. The rest of today's are 43 game-line calls for 129 credits and 6 prop calls for up to "
        "102 credits.\n" in output
    )
    assert odds_asked(transport) == []

    output = run("timed", "--spend")
    assert "  2:00 PM  game odds 2:00 PM           saved, 3 credits\n" in output
    # The books have listed both games now, so their closing snapshots are in the plan as well.
    assert "  game odds         43: 1 done, 42 to come\n" in output
    assert "  player props       6: 6 to come\n" in output
    assert (
        "Credits: 3 charged in this run. The Odds API says 19,997 remain, as of Nov 13, 2:00 PM.\n" in output
    )
    assert odds_asked(transport) == ["odds"]
    assert FAKE_KEY not in output

    # A later run without --spend fetches none of the odds in the plan, and says so.
    time.time = eastern(13, 9, 15)
    transport.requests.clear()
    output = run("timed")
    assert "1 odds pull in the plan is due and left out, because this is the dev copy and --spend" in output
    assert odds_asked(transport) == []

    output = run("credits")
    assert (
        "The Odds API says 19,997 credits remain and 3 are used, as of Nov 13, 2:00 PM. That is above the "
        "reserve of 2,000.\n" in output
    )
    assert "  game odds        43 calls, 129 credits planned, 3 charged: 1 done, 42 pending\n" in output
    assert "  player props      6 calls, up to 102 credits planned, 0 charged: 6 pending\n" in output
    assert (
        "Game odds were charged 3 of the 3 credits planned for the calls whose time has come, which is the "
        "plan.\n" in output
    )
    output = run("plan")
    assert "    game odds         43: 1 done, 1 pending, 41 to come\n" in output
    assert "  pending      game odds 2:15 PM\n" in output


def test_snapshots_in_between_are_held_back_while_credits_are_short(
    home: Path, with_key: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = with_key
    run("daily", "--spend")
    transport.odds.remaining = 1_900
    time.time = eastern(13, 9)
    output = run("timed", "--spend")
    assert (
        "The Odds API says 1,897 remain, as of Nov 13, 2:00 PM, which is under the reserve of 2,000.\n"
        in output
    )

    time.time = eastern(13, 9, 15)
    transport.requests.clear()
    output = run("timed", "--spend")
    assert (
        "  game odds 2:15 PM           held back: 1,897 credits remain, which is under the reserve\n"
        in output
    )
    assert odds_asked(transport) == []
    assert "as of Nov 13, 2:00 PM, which is under the reserve of 2,000." in run("credits")


def test_a_watched_evening_with_odds_and_the_buy_back_the_next_morning(
    home: Path, with_key: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = with_key
    run("daily", "--spend")
    time.time = eastern(13, 16, 58)
    output = run("timed", "--watch", "--spend")
    # The watch runs on to the closing snapshots, a minute before the books have the games start.
    assert "Watching until the last game's closing odds are in, shortly after 12:05 AM. Ctrl-C" in output
    assert (
        "Odds are on. The rest of today's are 11 game-line calls for 33 credits and 6 prop calls for up to "
        "102 credits.\n" in output
    )
    assert "  10:00 PM  game odds 10:00 PM          saved, 3 credits\n" in output
    assert "  10:15 PM  NYK at IND props 10:15 PM   saved, 17 credits\n" in output
    assert "  12:09 AM  game odds 12:09 AM          saved, 3 credits\n" in output
    assert "  12:09 AM  MIL at ORL props 12:09 AM   saved, 17 credits\n" in output
    assert "  game odds         43: 11 done, 32 missed\n" in output
    assert "  player props       6: 6 done\n" in output
    assert (
        "Credits: 135 charged in this run. The Odds API says 19,865 remain, as of Nov 14, 12:09 AM.\n"
        in output
    )
    assert time.now() >= eastern(13, 19, 10)

    output = run("credits")
    assert "  game odds        43 calls, 129 credits planned, 33 charged: 11 done, 32 missed\n" in output
    assert "  player props      6 calls, up to 102 credits planned, 102 charged: 6 done\n" in output
    assert "Game odds were charged 33 of the 129 credits planned, 74% under the plan.\n" in output
    assert (
        "  NYK at IND  starts 12:10 AM (the books' time)  game odds 1:00 before, props 0:59 before\n"
        in output
    )
    assert "Every game has a game-odds snapshot from the five minutes before its start.\n" in output

    # The next morning the labeled snapshots that were missed are bought back. Only the morning ones
    # were, at the cutoff and 15 minutes later: the watch was there for the others.
    time.time = eastern(14, 6, 5)
    output = run("daily", "--spend", "--dry-run")
    assert "      labeled odds snapshots that were missed, to buy back: 2, for 60 credits\n" in output
    assert odds_asked(transport)[-1] == "event_odds"
    output = run("daily", "--spend")
    assert "  game odds of Nov 13, 3:00 PM, bought back: saved, 30 credits\n" in output
    assert "  game odds of Nov 13, 3:15 PM, bought back: saved, 30 credits\n" in output
    assert (
        "Credits: 60 charged in this run. The Odds API says 19,805 remain, as of Nov 14, 11:05 AM.\n"
        in output
    )
    assert "      last night's games, played 2026-11-13: 2 games, 16 files to fetch\n" in output
    assert odds_asked(transport)[-1] == "historical_odds"
    output = run("credits", "--date", "2026-11-13")
    assert "  odds buy-backs    2 calls, 60 credits planned, 60 charged: 2 done\n" in output
    assert FAKE_KEY not in output
    # Nothing swish wrote holds the key. The settings file, which is the person's own, does.
    holding = [file for file in home.rglob("*") if file.is_file() and FAKE_KEY.encode() in file.read_bytes()]
    assert holding == [repo_paths(home).settings_file]


def test_the_daily_command_asks_again_for_an_incomplete_file_and_lists_it_after_a_week(
    home: Path, mornings: tuple[SavedResponses, FakeClock]
) -> None:
    transport, time = mornings
    game = next(each for each in schedule.read(transport.schedule).games if str(each.day) == "2026-11-11")
    transport.for_game["boxscorehustlev2", game.game_id] = stats_file(
        "boxscorehustlev2", game.game_id, all_zero
    )
    by_hand = len(gaps.load_seed(repo_paths(home)).rows)
    teams = f"{game.away} at {game.home}"

    # Thursday's first pull and Friday's second pull bring the same zeros. On Saturday the file is asked
    # for again.
    run("daily")
    time.advance(86400)
    run("daily")
    time.advance(86400)
    output = run("daily")
    assert "      game files that are missing or incomplete, asked for again: 1 to fetch" in output
    assert f"2026-11-11 {teams}  1 saved  asked for again" in output
    assert "Listed as a gap" not in output
    listed = run("gaps")
    assert "1 game file missing or incomplete, asked for again once a day and listed after 7 days" in listed
    assert f"{game.game_id}  hustle box score: every hustle statistic is zero  [asked on 3 days]" in listed
    assert (
        f"The list of known gaps: {by_hand} rows in the seed file, and 0 files swish listed by itself."
        in (listed)
    )

    # Wednesday is the seventh day of asking, and the run lists the file.
    for _ in range(4):
        time.advance(86400)
        output = run("daily")
    assert (
        f"Listed as a gap after 7 days of asking: 2026-11-11 {teams}, hustle box score (hollow). Every "
        "hustle statistic is zero. The newest copy still reads so, after the 7 days it was asked for, "
        "from 2026-11-12 to 2026-11-18. Listed by swish." in output
    )
    # The database's list has the row at once, for whatever reads the list there.
    with visit(repo_paths(home)) as db:
        rows = db.execute(
            "SELECT kind, checked_on::VARCHAR FROM ops.source_gaps WHERE game_id = ?", [game.game_id]
        ).fetchall()
    assert rows == [("hollow", "2026-11-18")]

    listed = run("gaps")
    assert "no game file is missing or incomplete without a row in the list." in listed
    assert f"{by_hand} rows in the seed file, and 1 file swish listed by itself." in listed
    assert f"2026-11-11 {teams} {game.game_id}  hustle box score (hollow), listed 2026-11-18: " in listed
    assert f"The database's list, ops.source_gaps, holds all {by_hand + 1} rows." in listed
    # The next morning it isn't asked for.
    time.advance(86400)
    assert "asked for again" not in run("daily")


def test_the_audit_command_names_a_file_the_archive_has_no_good_copy_of(
    home: Path, transport: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gaps, "load", lambda paths: Gaps())
    first, *_ = THURSDAY_GAMES
    transport.for_game["boxscorematchupsv3", first] = stats_file("boxscorematchupsv3", first, no_away_players)
    run("schedule")
    assert "31 saved, 1 turned down" in run("games", "--from", "2026-11-12")

    output = run("audit", "--from", "2026-11-11", "--to", "2026-11-12", code=1)
    assert "Missing, 1: the archive holds no good copy, and the list has no row." in output
    assert f"{first}  matchup box score\n" in output
    assert (
        "The live daily run asks for each again once a day and, after 7 days of asking, lists it as a gap "
        "by itself." in output
    )
    assert "Nothing new." not in output
    # Wednesday's games were never fetched. That is not a finding, and the command to fetch them is given.
    assert (
        "Never collected: 10 finished games from 2026-11-11 to 2026-11-11 have no files at all. "
        "`swish collect games --from 2026-11-11 --to 2026-11-11` fetches them." in output
    )

    # Listed as unavailable, it is no longer missing.
    monkeypatch.setattr(gaps, "load", lambda paths: Gaps((a_gap(first, "boxscorematchupsv3"),)))
    output = run("audit", "--from", "2026-11-12")
    assert "Missing" not in output and "Nothing new." in output
