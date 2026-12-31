"""The manifest is loaded from the companion files, and a rebuilt one matches the original."""

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.archive import (
    Archive,
    Companion,
    PendingError,
    Pull,
    Reply,
    companion_files,
    load_pending,
    read_companion,
    sync,
)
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


def add_row(db: duckdb.DuckDBPyConnection, file_id: int, path: str) -> None:
    db.execute(
        "INSERT INTO ops.source_files (file_id, source, endpoint, fetched_at, path, content_hash) "
        "VALUES (?, 'nba_stats', 'gamerotation', now(), ?, 'sha256:another')",
        [file_id, path],
    )


def manifest_path(paths: Paths, archive_path: str) -> str:
    return (paths.archive / archive_path).relative_to(paths.data).as_posix()


def pending_entry(paths: Paths, file_id: int) -> Path:
    return paths.archive_pending / f"{file_id:012d}.meta.json"


def rewrite(file: Path, **change: Any) -> None:
    """Change a companion or a pending entry where it is, leaving any other name it has alone."""
    record = json.loads(file.read_text())
    file.unlink()
    file.write_text(json.dumps(record | change))


def test_a_load_beside_another_passes_over_what_the_other_has_loaded(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)

    def read_as_another_load_ends(entry: Path) -> Companion:
        if entry.name.startswith("000000000003"):
            # The other load has listed the same entries, and is done with them before this one is.
            monkeypatch.setattr("swish.archive.manifest.read_companion", read_companion)
            assert load_pending(paths) == 9
        return read_companion(entry)

    monkeypatch.setattr("swish.archive.manifest.read_companion", read_as_another_load_ends)
    # The two it had read already are given their rows once, and the others are gone.
    assert load_pending(paths) == 2
    assert [row[0] for row in rows(paths)] == list(range(1, 10))
    assert list(paths.archive_pending.iterdir()) == []


def test_an_entry_that_cant_be_read_keeps_no_other_file_waiting(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    archive = a_day_of_pulls(paths)
    damaged = pending_entry(paths, 1)
    damaged.unlink()
    damaged.write_text("{ not json")

    # Batches of two: the first has the damaged entry, and the others must not wait behind it.
    with pytest.raises(PendingError, match="1 saved file can't be added") as raised:
        load_pending(paths, batch_rows=2)
    assert (raised.value.handled, len(raised.value.problems)) == (8, 1)
    assert "000000000001.meta.json can't be read" in raised.value.problems[0]
    assert [row[0] for row in rows(paths)] == list(range(2, 10))
    assert list(paths.archive_pending.iterdir()) == [damaged]

    # It is named each time until somebody looks, and what is saved since is loaded all the same.
    archive.save(game_pull("boxscorehustlev2"), json_reply())
    with pytest.raises(PendingError):
        load_pending(paths)
    assert [row[0] for row in rows(paths)] == list(range(2, 11))

    # The companion beside the file is sound, so a sync gives the file its row and clears the entry.
    assert sync(paths).added == 1
    assert load_pending(paths) == 0
    assert [row[0] for row in rows(paths)] == list(range(1, 11))


def test_a_file_whose_id_or_path_is_taken_is_named_and_not_dropped(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    taken = json.loads(pending_entry(paths, 1).read_text())["path"]
    rewrite(pending_entry(paths, 3), path=taken)  # Another file's path, in the same batch.
    rewrite(pending_entry(paths, 5), file_id=2)  # Another file's ID.
    with pytest.raises(PendingError, match="2 saved files can't be added") as raised:
        load_pending(paths)
    by_path, by_id = raised.value.problems
    assert f"{taken}: has file ID 3, and the manifest has that path under file ID 1." in by_path
    assert "has file ID 2, which the manifest gives to archive/nba_stats/gamerotation" in by_id
    assert [row[0] for row in rows(paths)] == [1, 2, 4, 6, 7, 8, 9]
    assert sorted(paths.archive_pending.iterdir()) == [pending_entry(paths, 3), pending_entry(paths, 5)]

    # The same when the row that has the path or the ID was there before.
    with pytest.raises(PendingError) as raised:
        load_pending(paths)
    assert raised.value.problems == [by_path, by_id]


def test_a_row_written_for_other_content_is_not_taken_for_the_files_own(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    with visit(paths) as db:
        add_row(db, 3, manifest_path(paths, json.loads(pending_entry(paths, 3).read_text())["path"]))
    with pytest.raises(PendingError) as raised:
        load_pending(paths)
    [problem] = raised.value.problems
    assert "the manifest has file ID 3 at that path, with a different hash." in problem
    assert list(paths.archive_pending.iterdir()) == [pending_entry(paths, 3)]


# What a sync does with the entry of a file that something is wrong with.


def path_taken(paths: Paths) -> None:
    """The manifest has file 3's path under another ID."""
    with visit(paths) as db:
        add_row(db, 99, manifest_path(paths, json.loads(pending_entry(paths, 3).read_text())["path"]))


def id_taken(paths: Paths) -> None:
    """The manifest has another path under file 3's ID."""
    with visit(paths) as db:
        add_row(db, 3, "archive/another/file.json.gz")


def other_content(paths: Paths) -> None:
    """The manifest has file 3 with another hash."""
    with visit(paths) as db:
        add_row(db, 3, manifest_path(paths, json.loads(pending_entry(paths, 3).read_text())["path"]))


@pytest.mark.parametrize("conflict", [path_taken, id_taken, other_content])
@pytest.mark.parametrize("meanwhile", [False, True])
def test_a_sync_keeps_the_entry_of_a_file_that_cant_have_its_row(
    home: Path, monkeypatch: pytest.MonkeyPatch, conflict: Callable[[Paths], None], meanwhile: bool
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    waiting = pending_entry(paths, 3)

    def once_the_manifest_was_read(record: Paths) -> Iterator[Path]:
        conflict(paths)
        yield from companion_files(record)

    if meanwhile:
        monkeypatch.setattr("swish.archive.manifest.companion_files", once_the_manifest_was_read)
    else:
        conflict(paths)
    report = sync(paths)
    monkeypatch.undo()

    # It is said, every other file has its row, and the load goes on saying it.
    assert (report.added, len(report.problems)) == (8, 1)
    assert list(paths.archive_pending.iterdir()) == [waiting]
    for _ in range(2):
        with pytest.raises(PendingError, match="1 saved file can't be added"):
            load_pending(paths)
        assert len(sync(paths).problems) == 1
    assert list(paths.archive_pending.iterdir()) == [waiting]

    # Once a person has put it right, the file gets its row and the entry goes.
    with visit(paths) as db:
        db.execute("DELETE FROM ops.source_files WHERE file_id IN (3, 99)")
    assert (sync(paths).added, load_pending(paths)) == (1, 0)
    assert list(paths.archive_pending.iterdir()) == []


def test_a_sync_keeps_the_entry_of_an_id_that_two_files_have(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    # The first in the order of the folders is the one that counts as having the ID.
    first, second = list(companion_files(paths))[1:3]
    file_id = read_companion(first).file_id
    pending_entry(paths, read_companion(second).file_id).unlink()
    rewrite(second, file_id=file_id)

    [problem] = sync(paths).problems

    assert f"has file ID {file_id}, which" in problem
    assert list(paths.archive_pending.iterdir()) == [pending_entry(paths, file_id)]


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


def test_a_companion_that_cant_be_read_is_a_problem_and_the_rest_are_synced(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    companions = list(companion_files(paths))
    broken = max(companions, key=lambda file: read_companion(file).file_id)
    whole = broken.read_text()
    broken.chmod(0o644)
    broken.write_text(whole[:40])

    for report in (sync(paths, dry_run=True), sync(paths)):
        assert report.added == len(companions) - 1
        [problem] = report.problems
        assert str(broken) in problem and "can't be read" in problem
    assert len(rows(paths)) == len(companions) - 1

    # Once the manifest has its row, the file isn't called missing: only its companion can't be read. And
    # its ID isn't handed out again, though no companion that can be read has it.
    broken.write_text(whole)
    assert sync(paths).added == 1
    broken.write_text(whole[:40])
    paths.archive_file_id_file.write_text("1\n")
    report = sync(paths)
    assert (report.missing, len(report.problems), report.counter_raised) == ([], 1, True)
    assert paths.archive_file_id_file.read_text() == f"{len(companions) + 1}\n"


def test_sync_moves_the_counter_past_the_files(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    paths.archive_file_id_file.write_text("3\n")
    assert sync(paths).counter_raised is True
    assert paths.archive_file_id_file.read_text() == "10\n"
    assert sync(paths).counter_raised is False


def test_loads_and_a_sync_that_run_at_once_give_each_file_one_row(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    a_day_of_pulls(paths)
    ids = sorted(read_companion(file).file_id for file in companion_files(paths))

    with ThreadPoolExecutor(4) as pool:
        loads = [pool.submit(load_pending, paths, 2) for _ in range(3)]
        synced = pool.submit(sync, paths, batch_rows=2)
        # None of them trips over an entry that another has finished with.
        assert all(load.result() <= len(ids) for load in loads)
        assert synced.result().wrong == []

    assert [row[0] for row in rows(paths)] == ids
    assert list(paths.archive_pending.iterdir()) == []
