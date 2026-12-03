"""The manifest is loaded from the companion files, and a rebuilt one matches the original."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from swish.archive import Archive, Pull, Reply, companion_files, load_pending, sync
from swish.archive import queries as archive_queries
from swish.common import Paths
from swish.db import migrate, visit
from tests.archive.helpers import GAME_DAY, GAME_ID, game_pull, json_reply, lineups_pull
from tests.helpers import FakeClock, repo_paths

ALL_COLUMNS = "SELECT * FROM ops.source_files ORDER BY file_id"


def rows(paths: Paths, query: str = archive_queries.ARCHIVE_FACTS) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(query).fetchall()


def a_day_of_pulls(paths: Paths) -> Archive:
    """A small archive with each kind of file: game files, a repeat, a PDF, a polled page and a reject."""
    clock = FakeClock()
    archive = Archive(paths, clock)
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        archive.save(game_pull(endpoint), json_reply({"endpoint": endpoint}))
        clock.advance(2.5)
    archive.save(
        Pull(
            "nba_injury", "injury_report", {"report": "05_15PM"}, "2025-26", GAME_DAY, label="report-0515PM"
        ),
        Reply(b"%PDF-1.7 a report", "pdf", 200),
    )
    archive.save(lineups_pull(), json_reply({"games": ["expected"]}), only_if_changed=True)
    archive.save(lineups_pull(), json_reply({"games": ["expected"]}), only_if_changed=True)
    archive.save(lineups_pull(), json_reply({"games": ["confirmed"]}), only_if_changed=True)
    archive.save(
        game_pull("playbyplay", source="nba_live"), Reply(b"{", "json", 200), rejected="not valid JSON"
    )
    clock.advance(48 * 3600)
    archive.save(game_pull("playbyplayv3", reason="repull"), json_reply({"endpoint": "corrected"}))
    odds = Pull(
        "odds_api",
        "historical_odds",
        {"date": "2023-12-13T23:59:00Z", "markets": "h2h,spreads,totals"},
        "2023-24",
        date(2023, 12, 13),
        slot_at=datetime(2023, 12, 13, 23, 59, tzinfo=UTC),
        reason="backfill",
        is_backfill=True,
    )
    archive.save(odds, json_reply({"data": []}, headers={"x-requests-last": "30"}))
    return archive


def test_pending_files_become_manifest_rows(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    assert rows(paths) == []
    assert len(list(paths.archive_pending.iterdir())) == 9

    assert load_pending(paths) == 9
    assert list(paths.archive_pending.iterdir()) == []
    assert load_pending(paths) == 0

    loaded = rows(paths, ALL_COLUMNS)
    assert [row[0] for row in loaded] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert loaded[0] == (
        1,
        "nba_stats",
        "playbyplayv3",
        '{"GameID": "0022500123"}',
        GAME_ID,
        GAME_DAY,
        datetime(2025, 11, 19, 11, 5, 12, tzinfo=UTC),
        "archive/nba_stats/playbyplayv3/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz",
        200,
        loaded[0][9],
        "pending",
        None,
        None,
        False,
        # No parser has read it yet.
        None,
        None,
        None,
    )
    assert loaded[0][9].startswith("sha256:")
    # A file a collector turned down is in the manifest, and marked so that it is never parsed.
    rejected = loaded[6]
    assert rejected[7].startswith("archive/_rejected/nba_live/playbyplay/2025-26/2025-11-18/")
    assert rejected[10:12] == ("skipped", "not valid JSON")
    # A backfill pull says so, because its fetch time is not when its content was known.
    assert loaded[8][2] == "historical_odds"
    assert loaded[8][13] is True
    assert loaded[8][5] == date(2023, 12, 13)


def test_a_manifest_rebuilt_from_the_companion_files_matches_the_original(home: Path) -> None:
    """Step C2's second pass condition."""
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    load_pending(paths)
    original = rows(paths, ALL_COLUMNS)
    assert len(original) == 9

    # The database is lost, and a new one is built from the migrations.
    paths.database_file.unlink()
    migrate(paths)
    assert rows(paths) == []

    report = sync(paths)
    assert (report.on_disk, report.in_manifest, report.added) == (9, 0, 9)
    assert report.missing == []
    assert report.problems == []
    # Every column matches, the file IDs among them, because each comes from a companion file.
    assert rows(paths, ALL_COLUMNS) == original


def test_sync_adds_only_what_is_missing_and_can_be_run_again(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    archive = a_day_of_pulls(paths)
    load_pending(paths)
    with visit(paths) as db:
        db.execute("UPDATE ops.source_files SET parse_status = 'parsed' WHERE file_id = 1")
        db.execute("DELETE FROM ops.source_files WHERE file_id IN (2, 5)")
    archive.save(game_pull("boxscorehustlev2"), json_reply())

    planned = sync(paths, dry_run=True)
    assert (planned.on_disk, planned.in_manifest, planned.added) == (10, 7, 3)
    assert len(rows(paths)) == 7
    assert len(list(paths.archive_pending.iterdir())) == 1

    done = sync(paths)
    assert done.added == 3
    assert [row[0] for row in rows(paths)] == list(range(1, 11))
    assert list(paths.archive_pending.iterdir()) == []
    # What the parsers recorded about a file is left alone.
    assert rows(paths, "SELECT parse_status FROM ops.source_files WHERE file_id = 1") == [("parsed",)]

    again = sync(paths)
    assert (again.on_disk, again.in_manifest, again.added) == (10, 10, 0)


def test_sync_reports_what_does_not_add_up(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    load_pending(paths)
    companions = list(companion_files(paths))

    # A file moved by hand no longer sits where its companion says.
    moved = next(file for file in companions if "gamerotation" in file.parts)
    elsewhere = paths.archive / "nba_stats" / "gamerotation" / "2025-26" / "2025-11-19"
    elsewhere.mkdir()
    moved.rename(elsewhere / moved.name)
    # A copy of a companion gives two files the same ID.
    copied = next(file for file in companions if "injury_report" in file.parts)
    data_file = copied.with_name(copied.name.removesuffix(".meta.json"))
    twin = copied.with_name("copy_" + copied.name)
    twin.write_text(copied.read_text().replace(data_file.name, "copy_" + data_file.name))

    report = sync(paths)
    assert report.added == 0
    assert report.missing == [
        "archive/nba_stats/gamerotation/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110514Z.json.gz"
    ]
    assert any("Was it moved?" in problem for problem in report.problems)
    assert any("has file ID 4, which" in problem for problem in report.problems)
    assert any("the manifest has file ID 4 as" in problem for problem in report.problems)
    assert len(report.problems) == 3


def test_sync_moves_the_counter_past_the_files(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    paths.archive_file_id_file.write_text("3\n")
    assert sync(paths).counter_raised is True
    assert paths.archive_file_id_file.read_text() == "10\n"
    assert sync(paths).counter_raised is False
