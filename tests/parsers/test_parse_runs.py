"""The commands that run several parsers: the daily run, the pre-game run and the full rebuild."""

from datetime import UTC, datetime, timedelta
from itertools import chain, count, repeat
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths
from swish.parsers import cli, rebuild, standing
from tests.helpers import FakeClock, seeded_database
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    GAME_ENDPOINTS,
    LINES_EVENING,
    LINES_EVENING_AT,
    LIVE,
    NOW,
    PLAY_BY_PLAY,
    PROPS_PRE_TIP,
    REPORT_SPURS,
    SCHEDULE_2026,
    SECOND_PLAY_BY_PLAY,
    SPURS_ROCKETS,
    game_players,
    injury_report,
    list_players,
    raw,
    rows,
    save,
    save_game_file,
    schedule_game,
    statuses,
)

FETCHED = datetime(2026, 12, 1, 11, tzinfo=UTC)
STEPS = [
    "schedule",
    "reference",
    "transactions",
    "games",
    "injuries",
    "referees",
    "lineups",
    "odds",
    "names",
    "rosters",
]


@pytest.fixture
def paths(home: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """A database with the seed tables loaded, and a stopwatch on which every parser takes 45 seconds."""
    ticks = count(step=45)
    monkeypatch.setattr(cli, "new_now", lambda: NOW)
    monkeypatch.setattr(cli, "stopwatch", lambda: float(next(ticks)))
    return seeded_database(home)


def run(*arguments: str, code: int = 0, typed: str | None = None) -> str:
    result = CliRunner().invoke(app, ["parse", *arguments], input=typed)
    assert result.exit_code == code, result.output
    return result.output


def steps_run(output: str) -> list[str]:
    """The parsers a run started, in order."""
    return [line.split()[2].rstrip(":") for line in output.splitlines() if line.startswith("swish parse ")]


def save_report(paths: Paths, clock: FakeClock, content: bytes | None = None) -> int:
    return save(
        paths,
        clock,
        "injury_report",
        injury_report(REPORT_SPURS) if content is None else content,
        source="nba_injury",
        season="2025-26",
        label="report-0530PM",
        extension="pdf",
    )


def save_archive(paths: Paths, clock: FakeClock) -> None:
    """A season's schedule, some players and one odds response, as the collectors file them."""
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2026), source="nba_live", season="2026-27")
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save(
        paths,
        FakeClock(LINES_EVENING_AT),
        "odds",
        raw(LINES_EVENING),
        source="odds_api",
        slot_at=LINES_EVENING_AT.replace(minute=15),
    )


TIMES = (
    "The run took 7 minutes 30 seconds: schedule 45 seconds, reference 45 seconds, transactions 45 seconds, "
    "games 45 seconds, injuries 45 seconds, referees 45 seconds, lineups 45 seconds, odds 45 seconds, "
    "names 45 seconds, rosters 45 seconds."
)


def test_the_daily_run_starts_every_parser_in_order_and_says_how_long_each_took(paths: Paths) -> None:
    save_archive(paths, FakeClock(FETCHED))

    said = run("daily")

    assert steps_run(said) == STEPS
    assert "2026-27: 69 games from file 1." in said
    assert "Read 1 odds response: 10 snapshots of a game, 588 prices." in said
    assert said.splitlines()[-1] == TIMES
    assert rows(paths, "SELECT count(*) FROM core.games") == [(69,)]
    # A second run finds nothing to read, and still starts each parser.
    again = run("daily")
    assert steps_run(again) == STEPS
    assert "No schedule file is waiting to be read." in again


def test_the_daily_run_goes_on_after_a_parser_that_ends_badly(paths: Paths) -> None:
    clock = FakeClock(FETCHED)
    save(paths, clock, "scheduleleaguev2", b"{}", source="nba_live", season="2026-27")
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save_report(paths, clock)

    said = run("daily", code=1)

    # The schedule can't be read, so the injury report has no games to be matched to. The players load.
    assert steps_run(said) == STEPS
    assert "The file isn't a season's schedule" in said
    assert "core.games is empty. Run `swish parse schedule` first." in said
    assert said.splitlines()[-2:] == [TIMES, "Ended badly: schedule, injuries. Each says why above."]
    assert rows(paths, "SELECT count(*) FROM ref.players") == [(29,)]


def test_a_response_with_a_game_that_isnt_on_the_schedule_is_read_once_and_not_every_minute(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_archive(paths, FakeClock(NOW - timedelta(hours=2)))
    run("daily")
    # Dallas at Sacramento, dated wrong by a book: a game of the next two weeks, and not on the schedule.
    evening = NOW + timedelta(minutes=1)
    next_week = (NOW + timedelta(days=9)).strftime("%Y-%m-%dT00:").encode()
    listed = raw(LINES_EVENING).replace(b"2026-11-19T00:", next_week)
    file_id = save(paths, FakeClock(evening), "odds", listed, source="odds_api", slot_at=evening)
    monkeypatch.setattr(cli, "new_now", lambda: evening + timedelta(minutes=1))
    said = run("pregame", "--limit", "50")
    assert steps_run(said) == ["odds"]
    assert "a game that may still be put on the schedule" in said
    assert statuses(paths)[file_id][0] == "pending"

    for minutes in (2, 3, 600):
        monkeypatch.setattr(cli, "new_now", lambda minutes=minutes: evening + timedelta(minutes=minutes))
        assert run("pregame", "--limit", "50") == "No pre-game file is waiting to be read.\n"

    # After two days it is read a last time.
    monkeypatch.setattr(cli, "new_now", lambda: evening + timedelta(days=2, minutes=1))
    assert steps_run(run("pregame", "--limit", "50")) == ["odds"]
    assert statuses(paths)[file_id][0] == "parsed"
    assert run("pregame", "--limit", "50") == "No pre-game file is waiting to be read.\n"


def test_the_pregame_run_reads_only_what_waits_and_keeps_what_it_could_not_read(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run("pregame") == "No pre-game file is waiting to be read.\n"
    assert standing.read_failures(paths) == []

    # Before the first load nothing is read, and the minute doesn't end badly.
    clock = FakeClock(NOW - timedelta(hours=2))
    save_report(paths, clock)
    assert run("pregame") == (
        "1 pre-game file waits to be read, and the schedule isn't loaded yet. `swish parse daily` loads "
        "everything, in order.\n"
    )
    save_archive(paths, clock)
    run("daily")

    # Two reports arrive, and the first isn't a PDF.
    clock.advance(60)
    bad = save_report(paths, clock, b"not a PDF")
    clock.advance(60)
    good = save_report(paths, clock)
    said = run("pregame", "--limit", "1", code=1)
    # After an injury report the rosters are worked out again: a report can show a player's new team.
    assert steps_run(said) == ["injuries", "rosters"]
    assert "1 report still to read." in said
    assert said.splitlines()[-1] == "Ended badly: injuries. Each says why above."
    assert (statuses(paths)[bad][0], statuses(paths)[good][0]) == ("failed", "pending")
    (failed,) = standing.read_failures(paths)
    assert (failed.parser, failed.files) == ("injury_reports", 1)
    assert failed.newest.endswith("report-0530PM_20261119T093100Z.pdf")
    assert failed.error is not None and failed.error.startswith("The report can't be opened as a PDF")

    # The next minute reads the other report. The one that failed isn't read twice.
    said = run("pregame", "--limit", "1")
    assert steps_run(said) == ["injuries", "rosters"]
    assert "Loaded 1 report" in said
    assert statuses(paths)[good][0] == "parsed"
    assert run("pregame", "--limit", "1") == "No pre-game file is waiting to be read.\n"
    assert len(standing.read_failures(paths)) == 1

    # A day after it was fetched, the report that failed is no longer told of.
    monkeypatch.setattr(cli, "new_now", lambda: NOW + timedelta(days=1))
    run("pregame")
    assert standing.read_failures(paths) == []


def scheduled_by_hand(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    """The saved schedule has neither of the two saved games, and the saved player index has few of
    their players. So the schedule step also puts the two games on the schedule, and the reference
    step also lists the players of one, as their files would have."""
    schedule_command, reference_command = cli.schedule_command, cli.reference_command

    def schedule(context: typer.Context) -> None:
        schedule_command(context)
        for game in (SPURS_ROCKETS, CELTICS_KNICKS):
            if not rows(paths, "SELECT 1 FROM core.games WHERE game_id = ?", game.game_id):
                schedule_game(paths, game)

    def reference(context: typer.Context) -> None:
        reference_command(context)
        listed = {player_id for (player_id,) in rows(paths, "SELECT player_id FROM ref.players")}
        list_players(
            paths,
            {
                player_id: name
                for player_id, name in game_players(SPURS_ROCKETS).items()
                if player_id not in listed
            },
        )

    monkeypatch.setattr(cli, "schedule_command", schedule)
    monkeypatch.setattr(cli, "reference_command", reference)


def loaded(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every kind of table filled: a game loaded in full, a game with box scores only, the injury report
    and the props of the first, the odds of an evening of this season, a copy of the transaction log
    and a team's roster."""
    scheduled_by_hand(paths, monkeypatch)
    clock = FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC))
    save_archive(paths, clock)
    for game in (SPURS_ROCKETS, CELTICS_KNICKS):
        for endpoint in GAME_ENDPOINTS:
            clock.advance(1)
            save_game_file(paths, clock, game, endpoint)
    save_game_file(paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, source=LIVE)
    save_game_file(paths, clock, SPURS_ROCKETS, SECOND_PLAY_BY_PLAY)
    save_report(paths, clock)
    save(
        paths,
        clock,
        "player_movement",
        raw("nba_transactions/player_movement_some_moves"),
        source="nba_transactions",
        season="2026-27",
    )
    save(
        paths,
        clock,
        "commonteamroster",
        raw("nba_stats/commonteamroster_1610612747_2024-25"),
        season="2024-25",
        label="LAL",
    )
    slot_at = datetime(2026, 1, 21, 0, 45, tzinfo=UTC)
    save(
        paths,
        FakeClock(datetime(2026, 11, 25, 3, 34, 41, tzinfo=UTC)),
        "historical_event_odds",
        raw(PROPS_PRE_TIP),
        source="odds_api",
        params={"date": str(slot_at)},
        slot_at=slot_at,
    )
    run("daily")


def test_a_rebuild_brings_every_table_back_with_the_same_rows(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(paths, monkeypatch)
    # A file a collector's check turned down is no parser's to read, before or after.
    turned_down = save(
        paths,
        FakeClock(FETCHED),
        "injury_report",
        b"<html>",
        source="nba_injury",
        season="2025-26",
        extension="pdf",
        rejected="not a PDF",
    )
    was = statuses(paths)[turned_down]
    assert was[:3] == ("skipped", None, None)
    before = rebuild.states(paths)
    assert {name for name, state in before.items() if not state.rows} == {"ref.player_seasons"}
    assert "ref.teams" not in before and "ops.game_loads" not in before
    teams = rows(paths, "SELECT count(*) FROM ref.teams")
    later = NOW + timedelta(days=30)
    monkeypatch.setattr(cli, "new_now", lambda: later)

    said = run("rebuild", "--yes")

    assert steps_run(said) == STEPS
    total = sum(state.rows for state in before.values())
    assert said.splitlines()[0] == (
        f"Emptied 24 tables of {total:,} rows, and put 21 files back on the work lists."
    )
    assert said.splitlines()[-3:] == [
        TIMES,
        f"The tables hold {total:,} rows.",
        "Every table came back with the same rows as before.",
    ]
    assert rebuild.states(paths) == before
    # Every row was written again, the seeded tables were left alone, and each game has a second load.
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.events") == [(later,)]
    assert rows(paths, "SELECT DISTINCT loaded_at FROM market.odds_snapshots") == [(later,)]
    assert rows(paths, "SELECT count(*) FROM ref.teams") == teams
    assert rows(paths, "SELECT game_id, count(*) FROM ops.game_loads GROUP BY ALL ORDER BY ALL") == [
        (CELTICS_KNICKS.game_id, 2),
        (SPURS_ROCKETS.game_id, 2),
    ]
    assert statuses(paths)[turned_down] == was


def test_a_rebuild_names_each_table_that_came_back_different(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(paths, monkeypatch)
    # Rows that no file in the archive gives: a price taken out, a player renamed, a stray official.
    rows(paths, "DELETE FROM market.odds WHERE rowid = (SELECT min(rowid) FROM market.odds) RETURNING 1")
    rows(paths, "UPDATE ref.players SET full_name = 'Somebody Else' WHERE player_id = ? RETURNING 1", 1627827)
    prices = rows(paths, "SELECT count(*) FROM market.odds")[0][0]

    said = run("rebuild", "--yes", code=1)

    assert said.splitlines()[-3:] == [
        "2 tables didn't come back as before:",
        f"  market.odds had {prices:,} rows and has {prices + 1:,}.",
        "  ref.players has the same number of rows, with different values in the column full_name.",
    ]


def test_a_rebuild_labels_the_odds_as_of_the_time_it_began(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The odds are loaded on the evening they were taken, when none of the next day's ten games has
    # started. So no snapshot is a close yet.
    that_night = LINES_EVENING_AT + timedelta(minutes=1)
    monkeypatch.setattr(cli, "new_now", lambda: that_night)
    save_archive(paths, FakeClock(FETCHED))
    run("daily")
    labels = "SELECT snapshot_label, is_late_close, count(*) FROM market.odds_snapshots GROUP BY ALL"
    assert rows(paths, labels) == [("interval", False, 10)]

    # A rebuild begins that night and the games start while it runs. It labels as of when it began.
    clock = chain([that_night], repeat(NOW))
    monkeypatch.setattr(cli, "new_now", lambda: next(clock))
    said = run("rebuild", "--yes")
    assert said.splitlines()[0].startswith("Emptied 24 tables")
    assert said.splitlines()[-1] == "Every table came back with the same rows as before."
    assert rows(paths, labels) == [("interval", False, 10)]
    assert rows(paths, "SELECT DISTINCT loaded_at FROM market.odds_snapshots") == [(NOW,)]

    # A rebuild after the games have started first labels the tables as they stand, as the next run of
    # the odds parser would have, so the closes it finds aren't a difference.
    monkeypatch.setattr(cli, "new_now", lambda: NOW)
    said = run("rebuild", "--yes")
    assert said.splitlines()[0] == (
        "Labels brought up to now on 10 snapshots first, as the next run would have."
    )
    assert said.splitlines()[-1] == "Every table came back with the same rows as before."
    assert rows(paths, labels) == [("closing", True, 10)]


def test_a_rebuild_asks_first_and_changes_nothing_when_told_no(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(paths, monkeypatch)
    before = rebuild.states(paths)
    total = sum(state.rows for state in before.values())

    said = run("rebuild", code=1, typed="n\n")

    assert said.startswith(
        f"This deletes {total:,} rows from the 24 tables the parsers fill in the test database, and loads "
        "them again from the archive. Go on? [y/N]: "
    )
    assert "Emptied" not in said
    assert rebuild.states(paths) == before
    assert rows(paths, "SELECT count(*) FROM ops.game_loads") == [(2,)]


def test_a_rebuild_of_empty_tables_has_nothing_to_compare(paths: Paths) -> None:
    save_archive(paths, FakeClock(FETCHED))

    said = run("rebuild", "--yes")

    assert said.splitlines()[0] == "Emptied 24 tables of 0 rows, and put 0 files back on the work lists."
    assert said.splitlines()[-2:] == [
        "The tables hold 834 rows.",
        "The tables were empty before, so there is nothing to compare the rebuild with.",
    ]


def test_differences_are_told_by_table_and_by_column() -> None:
    def state(rows: int, fingerprint: str, **columns: str) -> rebuild.TableState:
        return rebuild.TableState(rows, fingerprint, dict(columns))

    before = {
        "core.a": state(3, "1", id="1", name="1"),
        "core.b": state(1_200, "2", id="1", name="1"),
        "core.c": state(5, "3", id="1", name="1", label="1"),
        "core.d": state(5, "3", id="1", name="1", label="1"),
        "core.e": state(5, "3", id="1", name="1", label="1"),
    }
    after = {
        "core.a": state(3, "1", id="1", name="1"),
        "core.b": state(1_199, "4", id="2", name="2"),
        "core.c": state(5, "5", id="1", name="1", label="2"),
        "core.d": state(5, "5", id="2", name="2", label="2"),
        # Two rows that swapped their names have the values they had, in other rows.
        "core.e": state(5, "5", id="1", name="1", label="1"),
    }

    assert rebuild.differences(before, before) == []
    assert rebuild.differences(before, after) == [
        "core.b had 1,200 rows and has 1,199.",
        "core.c has the same number of rows, with different values in the column label.",
        "core.d has the same number of rows, with different values in the columns id, name and label.",
        "core.e has the same number of rows, with the same values in each column put together in other rows.",
    ]
