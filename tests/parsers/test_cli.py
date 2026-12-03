"""The swish parse commands: what a person types to load the schedule and the players."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.parsers import cli
from tests.helpers import FakeClock, repo_paths
from tests.parsers.helpers import NOW, SCHEDULE_2023, SCHEDULE_2026, raw, rows, save

FETCHED = datetime(2026, 12, 1, 11, tzinfo=UTC)


@pytest.fixture
def paths(home: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """A database with the seed tables loaded, as `swish db migrate` and `swish db seed` leave it."""
    monkeypatch.setattr(cli, "new_now", lambda: NOW)
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    return repo_paths(home)


def run(*arguments: str, code: int = 0) -> str:
    """Run one parse command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, ["parse", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_the_schedule_command_loads_each_season_and_says_what_it_left_out(paths: Paths) -> None:
    assert run("schedule") == "No schedule file is waiting to be read.\n"

    clock = FakeClock(FETCHED)
    past = save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2026), source="nba_live", season="2026-27")
    clock.advance(86400)
    newest = save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2026), source="nba_live", season="2026-27")

    assert run("schedule").splitlines() == [
        f"2023-24: 55 games from file {past}.",
        "  Left out, All-Star games: 1.",
        "  Left out, games against a team from outside the NBA: 3.",
        "  2 preseason games at a site that isn't in ref.venues, which is left empty for them.",
        f"2026-27: 69 games from file {newest}.",
        "  Left out, games whose teams aren't set yet: 1.",
        "  1 preseason game at a site that isn't in ref.venues, which is left empty for them.",
        "Skipped 1 older schedule file.",
        "Schedule context: 188 rows changed.",
    ]
    assert rows(paths, "SELECT count(*), min(loaded_at), max(loaded_at) FROM core.games") == [(124, NOW, NOW)]
    assert run("schedule") == "No schedule file is waiting to be read.\n"


def test_the_schedule_command_ends_badly_when_a_file_cannot_be_read(paths: Paths) -> None:
    clock = FakeClock(FETCHED)
    save(paths, clock, "scheduleleaguev2", b"{}", source="nba_live", season="2026-27")
    output = run("schedule", code=1)
    assert "1 file couldn't be read:" in output and "The file isn't a season's schedule" in output


def test_the_schedule_command_says_which_arena_needs_a_line_in_the_seed_file(paths: Paths) -> None:
    renamed = raw(SCHEDULE_2026).replace(b'"Scotiabank Arena"', b'"A New Name Arena"')
    save(paths, FakeClock(FETCHED), "scheduleleaguev2", renamed, source="nba_live", season="2026-27")
    output = run("schedule")
    assert (
        "  No arena matched for 5 games at A New Name Arena, Toronto. Add it to "
        "database/seeds/ref.venue_names.csv, and to ref.venues.csv if the building is new."
    ) in output
    assert rows(
        paths, "SELECT count(*) FROM core.games WHERE venue_id IS NULL AND season_type = 'regular'"
    ) == [(5,)]


def test_the_reference_command_loads_the_players_and_says_what_is_missing(paths: Paths) -> None:
    assert run("reference") == "No reference file is waiting to be read.\n"

    clock = FakeClock(FETCHED)
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save(
        paths,
        clock,
        "commonteamroster",
        raw("nba_stats/commonteamroster_1610612747_2024-25"),
        season="2024-25",
    )
    save(
        paths,
        clock,
        "leaguedashplayerstats",
        raw("nba_stats/leaguedashplayerstats_2026-27_some_players"),
        season="2026-27",
    )
    assert run("reference").splitlines() == [
        "Read 2 files and skipped 1 that a newer file replaces or that are of a season still being played.",
        "ref.players: 31 players, 31 added or changed. 17 have a birth date.",
        "The archive has no good copy of the draft history, so what it gives is empty.",
    ]

    clock.time = datetime(2027, 7, 2, tzinfo=UTC)
    save(
        paths,
        clock,
        "leaguedashplayerstats",
        raw("nba_stats/leaguedashplayerstats_2026-27_some_players"),
        season="2026-27",
    )
    save(paths, clock, "drafthistory", b"not JSON")
    output = run("reference", code=1)
    assert "ref.player_seasons: 10 rows for 1 season starting in 2026." in output
    assert "1 file couldn't be read:" in output and "has no DraftHistory table" in output


def test_the_status_command_shows_the_files_and_the_tables(paths: Paths) -> None:
    assert run("status").splitlines() == [
        "Files:",
        "  schedule   none in the archive",
        "  reference  none in the archive",
        "  0 waiting files of kinds no parser reads yet.",
        "core.games:",
        "  empty",
        "ref.players: 0 players, 0 with a birth date and 0 with a wingspan.",
        "ref.player_seasons: 0 rows for 0 seasons.",
    ]

    clock = FakeClock(FETCHED)
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")
    save(paths, clock, "scheduleleaguev2", b"{}", season="2022-23")
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save(paths, clock, "boxscoretraditionalv3", b"{}", season="2026-27")
    run("schedule", code=1)
    clock.advance(60)
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")

    assert run("status").splitlines() == [
        "Files:",
        "  schedule   1 to read, 1 parsed, 1 failed",
        "  reference  1 to read",
        "  1 waiting file of kinds no parser reads yet.",
        "core.games:",
        "  2023-24 preseason      8 games, 8 final, 2 with no arena matched",
        "  2023-24 regular       40 games, 40 final",
        "  2023-24 cup_final      1 game, 1 final",
        "  2023-24 play_in        2 games, 2 final",
        "  2023-24 playoffs       4 games, 4 final",
        "ref.players: 0 players, 0 with a birth date and 0 with a wingspan.",
        "ref.player_seasons: 0 rows for 0 seasons.",
    ]
