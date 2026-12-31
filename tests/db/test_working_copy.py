"""The working copy: long readers open it read-only, and neither wait for a writer nor keep one waiting."""

import os
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Environment, Paths, WrongEnvironmentError
from swish.db import (
    DatabaseError,
    MigrationError,
    connection,
    copy_being_read,
    migrate,
    newest_copy,
    read_copy,
    read_snapshot,
    refresh_working_copy,
    visit,
    visit_log,
)
from swish.db.visit_log import VisitNote
from tests.helpers import LOG_MIGRATION, REPO_ROOT, scratch_paths

THINGS = "CREATE SCHEMA ref; CREATE TABLE ref.things (thing_id INTEGER);"
MIGRATIONS = {"0001_create_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS}


def with_things(home: Path, count: int, environment: Environment = Environment.TEST) -> Paths:
    paths = scratch_paths(home, MIGRATIONS, environment=environment)
    migrate(paths)
    add_things(paths, range(count))
    return paths


def add_things(paths: Paths, numbers: range) -> None:
    with visit(paths) as db:
        db.executemany("INSERT INTO ref.things VALUES (?)", [(number,) for number in numbers])


def things(db: duckdb.DuckDBPyConnection) -> int:
    [(count,)] = db.execute("SELECT count(*) FROM ref.things").fetchall()
    return int(count)


def snapshots(paths: Paths) -> list[str]:
    """The names of the snapshots there are now, with what DuckDB keeps beside them."""
    return sorted(each.name for each in paths.db.glob("swish.snapshot.*"))


def test_the_working_copy_holds_the_database_as_it_was_when_copied(home: Path) -> None:
    paths = with_things(home, 3)

    file = refresh_working_copy(paths)
    add_things(paths, range(3, 10))

    assert file == paths.database_working_file == home / "data" / "test" / "db" / "swish.working.duckdb"
    with read_copy(paths) as copy:
        assert things(copy) == 3
    # Nothing is left beside it: no half-made copy, and no file of changes still to fold in.
    assert sorted(path.name for path in paths.db.iterdir()) == [
        "swish.duckdb",
        "swish.duckdb.lock",
        "swish.working.duckdb",
    ]


def test_a_reader_keeps_the_copy_it_opened_while_a_fresh_one_is_swapped_in(home: Path) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)

    with read_copy(paths) as long_reader:
        add_things(paths, range(3, 10))
        refresh_working_copy(paths)
        assert things(long_reader) == 3
    with read_copy(paths) as next_reader:
        assert things(next_reader) == 10


def test_readers_and_a_writer_never_wait_for_each_other(home: Path) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)

    with read_copy(paths) as one, read_copy(paths) as two:
        began = time.monotonic()
        add_things(paths, range(3, 6))
        refresh_working_copy(paths)
        # A reader may also open the copy while a visit to the database is under way.
        with visit(paths) as db, read_copy(paths) as three:
            assert time.monotonic() - began < 2
            # A program that still has the old copy open is given that one again, until it has closed
            # every reader. DuckDB keeps one open file for each path in a program.
            assert (things(db), things(one), things(two), things(three)) == (6, 3, 3, 3)
    with read_copy(paths) as fresh:
        assert things(fresh) == 6


def test_a_program_can_tell_which_copy_its_readers_were_given(home: Path) -> None:
    paths = with_things(home, 3)
    assert newest_copy(paths) is None and copy_being_read(paths) is None
    refresh_working_copy(paths)
    old = newest_copy(paths)

    with read_copy(paths) as first:
        assert copy_being_read(paths) == old is not None
        add_things(paths, range(3, 6))
        refresh_working_copy(paths)
        with read_copy(paths) as second:
            # DuckDB gives this reader the copy the first one has.
            assert (things(first), things(second)) == (3, 3)
            assert copy_being_read(paths) == old != newest_copy(paths)
        assert copy_being_read(paths) == old
    assert copy_being_read(paths) is None
    with read_copy(paths) as fresh:
        assert things(fresh) == 6 and copy_being_read(paths) == newest_copy(paths)


def test_readers_that_come_by_a_link_are_counted_with_the_others(home: Path, tmp_path: Path) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)
    old = newest_copy(paths)
    (tmp_path / "link").symlink_to(home, target_is_directory=True)
    linked = replace(paths, home=tmp_path / "link")

    with read_copy(paths):
        add_things(paths, range(3, 6))
        refresh_working_copy(paths)
        with read_copy(linked) as second:
            # DuckDB follows the link, and gives this reader the copy the first one has.
            assert things(second) == 3
            assert copy_being_read(linked) == copy_being_read(paths) == old != newest_copy(paths)
    assert copy_being_read(paths) is None and copy_being_read(linked) is None


def test_a_reader_that_fails_to_close_is_not_counted_for_ever(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)
    connect = duckdb.connect

    class FailsToClose:
        def __init__(self, real: duckdb.DuckDBPyConnection) -> None:
            self.real = real

        def __getattr__(self, name: str) -> Any:
            return getattr(self.real, name)

        def close(self) -> None:
            self.real.close()
            raise duckdb.IOException("The disk went away.")

    with monkeypatch.context() as patched:
        patched.setattr(duckdb, "connect", lambda *args, **how: FailsToClose(connect(*args, **how)))
        with pytest.raises(duckdb.IOException, match="went away"), read_copy(paths):
            assert copy_being_read(paths) == newest_copy(paths)

    assert copy_being_read(paths) is None
    add_things(paths, range(3, 6))
    refresh_working_copy(paths)
    with read_copy(paths) as fresh:
        assert things(fresh) == 6 and copy_being_read(paths) == newest_copy(paths)


def test_a_copy_swapped_in_as_it_is_opened_is_opened_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)
    connect, opened = duckdb.connect, 0

    def swapped_before(file: str, **how: Any) -> duckdb.DuckDBPyConnection:
        nonlocal opened
        if file == str(paths.database_working_file):
            opened += 1
            if opened == 1:
                add_things(paths, range(3, 6))
                refresh_working_copy(paths)
        return connect(file, **how)

    monkeypatch.setattr(duckdb, "connect", swapped_before)
    with read_copy(paths) as reader:
        assert things(reader) == 6 and copy_being_read(paths) == newest_copy(paths)
    assert opened == 2


def test_two_threads_make_the_copy_at_once_and_neither_spoils_it(home: Path) -> None:
    paths = with_things(home, 3)
    with ThreadPoolExecutor(4) as pool:
        made = list(pool.map(lambda _: refresh_working_copy(paths), range(8)))
    assert set(made) == {paths.database_working_file}
    with read_copy(paths) as copy:
        assert things(copy) == 3
    assert [each.name for each in paths.db.glob("swish.working.*")] == ["swish.working.duckdb"]


def test_the_copy_has_the_time_it_was_made(home: Path) -> None:
    paths = with_things(home, 3)
    os.utime(paths.database_file, (0, 0))
    before = time.time()
    assert refresh_working_copy(paths).stat().st_mtime >= before - 1


def test_the_copy_can_only_be_read(home: Path) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)
    with read_copy(paths) as copy, pytest.raises(duckdb.Error, match="read-only"):
        copy.execute("INSERT INTO ref.things VALUES (99)")


def test_there_is_no_copy_to_read_until_one_is_made(home: Path) -> None:
    paths = scratch_paths(home, MIGRATIONS)
    with pytest.raises(DatabaseError, match=r"There is no test database .* Run `swish db migrate`"):
        refresh_working_copy(paths)
    migrate(paths)
    wanted = r"no working copy of the test database .* Run `swish db copy`"
    with pytest.raises(DatabaseError, match=wanted), read_copy(paths):
        pass


def test_a_copy_behind_the_code_is_refused(home: Path) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)
    (paths.migrations_dir / "0003_more.sql").write_text("CREATE TABLE ref.more (more_id INTEGER);")

    wanted = r"working copy .* is behind this code\. It lacks: 0003_more\.sql"
    with pytest.raises(MigrationError, match=wanted), read_copy(paths):
        pass

    migrate(paths)
    refresh_working_copy(paths)
    with read_copy(paths) as copy:
        assert copy.execute("SELECT count(*) FROM ref.more").fetchall() == [(0,)]


def test_a_program_in_dev_reads_the_live_copy_and_writes_nothing_there(home: Path) -> None:
    live = with_things(home, 4, Environment.LIVE)
    refresh_working_copy(live)
    dev = scratch_paths(home, MIGRATIONS, environment=Environment.DEV)
    before = {path.name: path.stat().st_mtime_ns for path in live.db.iterdir()}

    with read_copy(dev.for_reading(Environment.LIVE)) as copy:
        assert things(copy) == 4

    assert {path.name: path.stat().st_mtime_ns for path in live.db.iterdir()} == before
    # Making the live copy is the live system's own job.
    with pytest.raises(WrongEnvironmentError):
        refresh_working_copy(dev.for_reading(Environment.LIVE))


def test_changes_a_stopped_program_left_beside_the_database_are_in_the_copy(home: Path) -> None:
    paths = with_things(home, 3)
    # A program that is killed part way leaves its last changes in a file beside the database. An
    # open connection that has not yet folded its changes in leaves the same on disk.
    outside = duckdb.connect(str(paths.database_file))
    try:
        outside.execute("INSERT INTO ref.things VALUES (3), (4)")
        assert paths.database_file.with_name("swish.duckdb.wal").is_file()
        refresh_working_copy(paths)
    finally:
        outside.close()

    with read_copy(paths) as copy:
        assert things(copy) == 5
    assert not paths.database_working_file.with_name("swish.working.duckdb.wal").exists()


def test_the_copy_is_not_made_inside_a_visit(home: Path) -> None:
    paths = with_things(home, 3)
    with visit(paths), pytest.raises(DatabaseError, match="already open in this program"):
        refresh_working_copy(paths)


# The commands.


def test_a_snapshot_is_the_database_as_it_is_and_keeps_nobody_waiting(home: Path) -> None:
    paths = with_things(home, 3)
    refresh_working_copy(paths)
    add_things(paths, range(3, 5))

    with read_snapshot(paths) as snapshot:
        assert things(snapshot) == 5
        # The database is free, and what is written to it now isn't in the snapshot.
        with visit(paths, timeout=0) as db:
            db.execute("INSERT INTO ref.things VALUES (5)")
        assert things(snapshot) == 5
        with pytest.raises(duckdb.InvalidInputException, match="read-only"):
            snapshot.execute("INSERT INTO ref.things VALUES (6)")

    assert snapshots(paths) == []
    with read_snapshot(paths) as snapshot:
        assert things(snapshot) == 6


def test_every_reader_has_a_snapshot_of_its_own(home: Path) -> None:
    paths = with_things(home, 3)

    with read_snapshot(paths) as first:
        add_things(paths, range(3, 5))
        with read_snapshot(paths) as second:
            assert (things(first), things(second)) == (3, 5)
            assert len(snapshots(paths)) == 2
        # The one that ended took only its own copy with it.
        assert things(first) == 3 and len(snapshots(paths)) == 1
    assert snapshots(paths) == []


def test_a_snapshot_a_stopped_program_left_behind_is_deleted_and_a_running_ones_is_kept(home: Path) -> None:
    paths = with_things(home, 3)
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait(timeout=30)
    left = [
        paths.database_snapshot_file(gone.pid, 1),
        paths.db / f"swish.snapshot.{gone.pid}.1.duckdb.wal",
        # The one name every snapshot had before each had its own.
        paths.db / "swish.snapshot.duckdb",
    ]
    for file in left:
        file.write_bytes(b"half a file")
    (paths.db / f"swish.snapshot.{gone.pid}.2.duckdb.tmp").mkdir()
    # Working copies that were never finished, by names given then and now, one of them half cloned.
    unfinished = [f"{gone.pid}.tmp", f"{gone.pid}.3.tmp", f"{gone.pid}.4.tmp.0a1b.part"]
    for name in unfinished:
        (paths.db / f"swish.working.duckdb.{name}").write_bytes(b"half a file")
    paths.database_working_file.write_bytes(b"the working copy")
    in_use = paths.database_snapshot_file(os.getppid(), 1)
    in_use.write_bytes(b"another program's")

    with read_snapshot(paths) as snapshot:
        assert things(snapshot) == 3

    assert snapshots(paths) == [in_use.name]
    assert [each.name for each in paths.db.glob("swish.working.*")] == ["swish.working.duckdb"]


def test_a_snapshot_that_cant_be_opened_is_said_in_words(home: Path) -> None:
    paths = with_things(home, 3)
    paths.database_file.write_bytes(b"\0" * 20_000)
    with pytest.raises(DatabaseError, match="can't be opened"), read_snapshot(paths):
        pass
    assert snapshots(paths) == []


def test_changes_beside_the_database_that_cant_be_read_are_not_dropped(home: Path) -> None:
    paths = with_things(home, 3)
    # The changes of another database, where DuckDB would look for this one's.
    with duckdb.connect(str(paths.db / "another.duckdb")) as another:
        another.execute("CREATE TABLE things (thing_id INTEGER)")
        another.execute("CHECKPOINT")
        another.execute("PRAGMA disable_checkpoint_on_shutdown")
        another.execute("INSERT INTO things VALUES (1)")
    (paths.db / "another.duckdb.wal").replace(paths.db / "swish.duckdb.wal")
    refused = pytest.raises(DatabaseError, match="changes kept beside the database can't be read")
    with refused, read_snapshot(paths):
        pass
    assert snapshots(paths) == []


def test_a_snapshot_of_a_database_behind_the_code_is_refused_and_deleted(home: Path) -> None:
    paths = with_things(home, 3)
    (paths.migrations_dir / "0003_more.sql").write_text("CREATE TABLE ref.more (more_id INTEGER);")
    with pytest.raises(MigrationError, match="0003_more"), read_snapshot(paths):
        pass
    assert snapshots(paths) == []


def test_db_copy_makes_the_copy_and_db_status_shows_it(home: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    assert "working copy none yet. Run `swish db copy`." in runner.invoke(app, ["db", "status"]).output

    copied = runner.invoke(app, ["db", "copy"])

    assert copied.exit_code == 0, copied.output
    file = home / "data" / "test" / "db" / "swish.working.duckdb"
    assert f"The working copy is at {file}" in copied.output.replace("\n", "")
    assert file.is_file()
    assert f"working copy {file}  made 20" in runner.invoke(app, ["db", "status"]).output.replace("\n", "")


def test_db_copy_says_when_there_is_no_database(home: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    result = runner.invoke(app, ["db", "copy"])
    assert result.exit_code == 1
    assert "Run `swish db migrate`" in str(result.exception)


# The record of long waits and slow visits.


def notes(paths: Paths) -> list[VisitNote]:
    days = sorted(date.fromisoformat(file.parent.name) for file in paths.logs.glob("*/database.jsonl"))
    return [note for day in days for note in visit_log.read(paths, day)]


def test_an_ordinary_visit_is_not_written_down(home: Path) -> None:
    paths = with_things(home, 3)
    assert notes(paths) == []


def test_a_slow_visit_is_written_down(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = with_things(home, 3)
    monkeypatch.setattr(connection, "SLOW_VISIT_SECONDS", 0.05)

    with visit(paths):
        time.sleep(0.1)

    (note,) = notes(paths)
    assert note.held_seconds >= 0.1
    assert note.waited_seconds < 0.05
    assert note.waited_for is None


def test_a_long_wait_is_written_down_with_the_thread_that_was_waited_for(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = with_things(home, 3)
    monkeypatch.setattr(connection, "RECORD_WAIT_SECONDS", 0.1)
    inside = threading.Event()

    def a_long_visit() -> None:
        with visit(paths):
            inside.set()
            time.sleep(0.3)

    other = threading.Thread(target=a_long_visit)
    other.start()
    inside.wait(timeout=10)
    with visit(paths):
        pass
    other.join(timeout=10)

    (note,) = notes(paths)
    assert 0.1 <= note.waited_seconds < 5
    assert note.waited_for == "another thread of this program"


_A_LONG_VISIT = """
    import sys, time
    from pathlib import Path
    from swish.common import Environment
    from swish.db import visit
    from tests.helpers import make_paths

    home = Path(sys.argv[1])
    with visit(make_paths(home, Environment.TEST)):
        (home / "inside").write_text("x")
        time.sleep(0.6)
"""


def test_a_long_wait_names_the_program_that_was_waited_for(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = with_things(home, 3)
    monkeypatch.setattr(connection, "RECORD_WAIT_SECONDS", 0.1)
    program = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(_A_LONG_VISIT), str(home), "nightly-load"],
        cwd=REPO_ROOT,
    )
    deadline = time.monotonic() + 30
    while not (home / "inside").exists():
        assert program.poll() is None and time.monotonic() < deadline
        time.sleep(0.01)

    with visit(paths) as db:
        assert things(db) == 3
    assert program.wait(timeout=10) == 0

    (note,) = notes(paths)
    assert note.waited_seconds >= 0.1
    assert note.waited_for == f"swish {home} nightly-load (process {program.pid})"


def test_a_long_wait_to_make_a_copy_is_written_down_too(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = with_things(home, 3)
    monkeypatch.setattr(connection, "RECORD_WAIT_SECONDS", 0.0)
    refresh_working_copy(paths)
    [note] = notes(paths)
    assert note.where is not None and "test_a_long_wait_to_make_a_copy" in note.where


def test_half_a_line_in_the_record_is_passed_over(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = with_things(home, 3)
    monkeypatch.setattr(connection, "SLOW_VISIT_SECONDS", 0.0)
    with visit(paths):
        pass
    (file,) = paths.logs.glob("*/database.jsonl")
    with file.open("a") as handle:
        handle.write('{"at": "2026-11-')

    assert len(notes(paths)) == 1
