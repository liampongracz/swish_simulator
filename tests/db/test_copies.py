"""A database is copied while no program is part way through a write, without writing on its side."""

import threading
import time
from pathlib import Path

import duckdb
import pytest

from swish.common import Environment, clone_file
from swish.db import DatabaseError, copy_database, migrate, visit
from swish.db.connection import take_turn
from tests.helpers import LOG_MIGRATION, scratch_paths


def test_another_environments_database_is_copied_for_reading(home: Path, tmp_path: Path) -> None:
    live = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION}, environment=Environment.LIVE)
    migrate(live)
    dev = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION}, environment=Environment.DEV)
    before = sorted(file.name for file in live.db.iterdir())

    target = dev.writable(dev.database_file)
    assert copy_database(dev.for_reading(Environment.LIVE), target) is True

    with visit(dev) as db:
        assert db.execute("SELECT count(*) FROM ops.schema_migrations").fetchall() == [(1,)]
    assert sorted(file.name for file in live.db.iterdir()) == before


def test_there_is_nothing_to_copy_before_a_database_exists(home: Path, tmp_path: Path) -> None:
    live = scratch_paths(home, environment=Environment.LIVE)
    assert copy_database(live, tmp_path / "copy.duckdb") is False
    assert not (tmp_path / "copy.duckdb").exists()


def test_a_copy_replaces_an_older_one_with_the_changes_kept_beside_it(home: Path, tmp_path: Path) -> None:
    """DuckDB would fold a file of changes it finds beside the new copy into it."""
    paths = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION})
    migrate(paths)
    target = tmp_path / "copy.duckdb"
    assert copy_database(paths, target) is True
    wal = target.with_name("copy.duckdb.wal")
    wal.write_bytes(b"changes to the older copy")
    inode = target.stat().st_ino
    kept = target.with_name("kept")
    kept.hardlink_to(target)

    assert copy_database(paths, target) is True

    assert not wal.exists() and target.stat().st_ino != inode
    with duckdb.connect(str(target), read_only=True) as copy:
        assert copy.execute("SELECT count(*) FROM ops.schema_migrations").fetchall() == [(1,)]


def test_a_database_is_never_copied_over_itself(home: Path, tmp_path: Path) -> None:
    paths = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION})
    migrate(paths)
    link = tmp_path / "link.duckdb"
    link.symlink_to(paths.database_file)

    for target in (paths.database_file, link):
        with pytest.raises(DatabaseError, match="is the database itself"):
            copy_database(paths, target)

    with visit(paths) as db:
        assert db.execute("SELECT count(*) FROM ops.schema_migrations").fetchall() == [(1,)]


def test_a_copy_asked_for_inside_a_visit_is_refused_and_does_not_wait_for_ever(
    home: Path, tmp_path: Path
) -> None:
    paths = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION})
    migrate(paths)
    with visit(paths), pytest.raises(DatabaseError, match="already open in this program"):
        copy_database(paths, tmp_path / "copy.duckdb")
    assert copy_database(paths, tmp_path / "copy.duckdb") is True


def test_a_copy_is_made_again_if_the_database_is_first_opened_meanwhile(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a lock file no program has opened the database, until one does while it is copied."""
    paths = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION})
    migrate(paths)
    paths.database_lock_file.unlink()
    clone = clone_file
    copied = 0

    def opened_meanwhile(source: Path, target: Path) -> None:
        nonlocal copied
        copied += 1
        clone(source, target)
        if copied == 1:
            with visit(paths) as db:
                db.execute("CREATE TABLE ops.written_meanwhile (n INTEGER)")

    monkeypatch.setattr("swish.db.copies.clone_file", opened_meanwhile)

    assert copy_database(paths, tmp_path / "copy.duckdb") is True

    assert copied == 2
    with duckdb.connect(str(tmp_path / "copy.duckdb"), read_only=True) as copy:
        assert copy.execute("SELECT count(*) FROM ops.written_meanwhile").fetchall() == [(0,)]


def test_the_copy_waits_for_a_visit_to_end(home: Path, tmp_path: Path) -> None:
    paths = scratch_paths(home, {"0001_create_log.sql": LOG_MIGRATION})
    migrate(paths)
    copied_at: list[float] = []

    def copy() -> None:
        copy_database(paths, tmp_path / "copy.duckdb")
        copied_at.append(time.monotonic())

    with take_turn(paths.database_lock_file):
        worker = threading.Thread(target=copy)
        worker.start()
        time.sleep(0.3)
        assert copied_at == []
        released_at = time.monotonic()
    worker.join(timeout=10)
    assert copied_at and copied_at[0] >= released_at
