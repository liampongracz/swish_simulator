"""Every program opens the database through one door, one at a time, in its own environment."""

import logging
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import EASTERN, Environment, WrongEnvironmentError
from swish.db import (
    DatabaseBusyError,
    DatabaseError,
    MigrationError,
    connection,
    copies,
    migrate,
    transaction,
    visit,
    visit_log,
)
from tests.helpers import LOG_MIGRATION, repo_paths, scratch_paths


def test_a_visit_reads_and_writes_the_database(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with visit(paths) as db:
        db.execute("CREATE TABLE ref.things (thing_id INTEGER, seen_at TIMESTAMPTZ)")
        db.execute("INSERT INTO ref.things VALUES (1, '2026-01-02 19:30:00-05')")
    with visit(paths) as db:
        [(thing_id, seen_at)] = db.execute("SELECT * FROM ref.things").fetchall()
    assert thing_id == 1
    assert seen_at == datetime(2026, 1, 3, 0, 30, tzinfo=UTC)


def test_the_database_is_where_paths_says(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    assert paths.database_file == home / "data" / "test" / "db" / "swish.duckdb"
    assert paths.database_file.is_file()
    assert paths.database_lock_file.is_file()


def test_a_visit_is_refused_before_the_first_migration(home: Path) -> None:
    with pytest.raises(MigrationError, match="has no tables yet"), visit(repo_paths(home)):
        pass


def test_a_visit_is_refused_when_the_database_is_behind_the_code(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION})
    migrate(paths)
    (paths.migrations_dir / "0002_things.sql").write_text("CREATE TABLE ops.things (thing_id INTEGER);")
    with pytest.raises(MigrationError, match=r"behind this code.*0002_things\.sql"), visit(paths):
        pass
    migrate(paths)
    with visit(paths) as db:
        assert db.execute("SELECT count(*) FROM ops.things").fetchall() == [(0,)]


def test_a_visit_is_refused_when_the_data_folder_is_missing(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION})
    paths.db.rmdir()
    with pytest.raises(DatabaseError, match="swish doctor"):
        migrate(paths)


def test_dev_cannot_open_the_live_database(home: Path) -> None:
    live = repo_paths(home, Environment.LIVE)
    migrate(live)
    dev = repo_paths(home, Environment.DEV)
    migrate(dev)
    with visit(dev) as db:
        db.execute("CREATE TABLE ref.dev_only (x INTEGER)")
    with visit(live) as db:
        assert db.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'dev_only'"
        ).fetchall() == [(0,)]
    # Even code that builds the live path by hand is stopped by the write guard.
    with pytest.raises(WrongEnvironmentError):
        dev.writable(live.database_file)


def test_a_visit_inside_a_visit_is_refused(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with visit(paths), pytest.raises(DatabaseError, match="already open"), visit(paths):
        pass
    with visit(paths):  # The door works again afterwards.
        pass


def test_a_second_thread_waits_its_turn(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    order: list[str] = []

    def second() -> None:
        with visit(paths):
            order.append("second in")

    with visit(paths):
        thread = threading.Thread(target=second)
        thread.start()
        time.sleep(0.2)
        order.append("first out")
    thread.join(timeout=10)
    assert order == ["first out", "second in"]


def test_a_second_program_waits_its_turn(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl, sys, time\n"
            "handle = open(sys.argv[1], 'a')\n"
            "fcntl.flock(handle, fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "time.sleep(0.5)\n",
            str(paths.database_lock_file),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "locked"
    started = time.monotonic()
    with visit(paths) as db:
        waited = time.monotonic() - started
        assert db.execute("SELECT 1").fetchall() == [(1,)]
    holder.wait(timeout=10)
    assert waited > 0.3


def test_a_slow_visit_is_written_down_with_the_job_and_the_function_that_made_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    monkeypatch.setattr(connection, "SLOW_VISIT_SECONDS", 0.05)
    monkeypatch.setattr(visit_log, "this_program", lambda: "swish lane run")

    def price_a_run() -> str:
        with visit(paths):
            time.sleep(0.1)
            return paths.database_lock_file.read_text(encoding="utf-8")

    with visit_log.working_on("projection_runs"):
        holder = price_a_run()
    price_a_run()

    assert holder == f"swish lane run, job projection_runs (process {os.getpid()})\n"
    in_a_lane, by_hand = visit_log.read(paths, datetime.now(EASTERN).date())
    assert in_a_lane.job == "projection_runs" and by_hand.job is None
    assert in_a_lane.where is not None and in_a_lane.where.endswith("<locals>.price_a_run")
    assert by_hand.where == in_a_lane.where
    assert in_a_lane.who.startswith("swish lane run, job projection_runs, in ")
    assert 0 < in_a_lane.opening_seconds < in_a_lane.held_seconds
    assert 0 < in_a_lane.closing_seconds < in_a_lane.held_seconds


def test_a_line_from_before_the_job_was_written_down_is_still_read(home: Path) -> None:
    paths = repo_paths(home)
    day = datetime.now(EASTERN).date()
    file = paths.database_visits_file(day)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        '{"at": "2026-12-23T22:15:11+00:00", "pid": 71, "command": "swish lane run", "waited_seconds": 0.0, '
        '"held_seconds": 170.1, "waited_for": null}\n',
        encoding="utf-8",
    )
    (note,) = visit_log.read(paths, day)
    assert (note.who, note.job, note.where, note.closing_seconds) == ("swish lane run", None, None, 0.0)


# A program that takes the lock as the door does, says who it is, and keeps it for the seconds given.
HOLD_THE_LOCK = """
import fcntl, sys, time
handle = open(sys.argv[1], "a")
fcntl.flock(handle, fcntl.LOCK_EX)
handle.truncate(0)
handle.write("swish features update (process 4242)\\n")
handle.flush()
print("locked", flush=True)
time.sleep(float(sys.argv[2]))
"""


def holding_the_lock(lock_file: Path, seconds: float) -> subprocess.Popen[str]:
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_THE_LOCK, str(lock_file), str(seconds)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "locked"
    return holder


def test_a_visit_that_waits_only_so_long_gives_up_and_names_the_program_it_waited_for(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    holder = holding_the_lock(paths.database_lock_file, 60)
    try:
        started = time.monotonic()
        with (
            pytest.raises(DatabaseBusyError, match=r"busy.*held by swish features update \(process 4242\)"),
            visit(paths, timeout=0.2),
        ):
            pass
        assert 0.2 <= time.monotonic() - started < 5
    finally:
        holder.kill()
        holder.wait(timeout=10)
    # It is written down with the other long waits, so the health page can show it.
    [note] = visit_log.read(paths, datetime.now(EASTERN).date())
    assert note.waited_seconds >= 0.2 and note.held_seconds == 0.0
    assert note.waited_for == "swish features update (process 4242)"
    # The door works again once the lock is free.
    with visit(paths, timeout=0.2):
        pass


def test_a_visit_that_waits_only_so_long_gets_its_turn_if_the_lock_is_let_go_in_time(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    holder = holding_the_lock(paths.database_lock_file, 0.3)
    with visit(paths, timeout=20.0) as db:
        assert db.execute("SELECT 1").fetchall() == [(1,)]
    holder.wait(timeout=10)


def test_a_visit_gives_up_on_another_thread_as_it_does_on_another_program(home: Path) -> None:
    """Streamlit runs each reader's page in a thread of one program."""
    paths = repo_paths(home)
    migrate(paths)
    raised: list[BaseException] = []

    def second() -> None:
        try:
            with visit(paths, timeout=0.1):
                pass
        except DatabaseError as error:
            raised.append(error)

    with visit(paths):
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(timeout=10)
    [error] = raised
    assert isinstance(error, DatabaseBusyError) and error.holder == "another thread of this program"
    with visit(paths, timeout=0.1):
        pass


def test_a_program_holding_the_file_outside_the_door_gives_a_clear_error(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    outsider = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys, time\n"
            "connection = duckdb.connect(sys.argv[1])\n"
            "print('open', flush=True)\n"
            "time.sleep(30)\n",
            str(paths.database_file),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert outsider.stdout is not None
        assert outsider.stdout.readline().strip() == "open"
        with pytest.raises(DatabaseError, match="Another program may have it open"), visit(paths):
            pass
    finally:
        outsider.kill()
        outsider.wait(timeout=10)
    with visit(paths):  # Once the other program has gone, the door opens again.
        pass


def test_slow_visits_and_long_waits_are_logged(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    monkeypatch.setattr(connection, "SLOW_VISIT_SECONDS", 0.0)
    monkeypatch.setattr(connection, "LONG_WAIT_SECONDS", 0.0)
    with caplog.at_level(logging.WARNING), visit(paths):
        pass
    assert "Waited" in caplog.text
    assert "took" in caplog.text


# A view that joins a table twice, read twice by one statement, as a view with a home team's row and an
# away team's row is read to get a row for each team.
TWO_SIDES = """
CREATE TABLE core.games (game_id VARCHAR PRIMARY KEY, home INTEGER NOT NULL, away INTEGER NOT NULL);
CREATE TABLE core.sides (
    game_id VARCHAR NOT NULL, team INTEGER NOT NULL, rest INTEGER, PRIMARY KEY (game_id, team)
);
INSERT INTO core.games VALUES ('1', 10, 20), ('2', 11, 21);
INSERT INTO core.sides VALUES ('1', 10, 100), ('1', 20, 200), ('2', 11, 101), ('2', 21, 201);
CREATE VIEW core.both AS
    SELECT games.game_id, games.home, games.away, home.rest AS home_rest, away.rest AS away_rest
    FROM core.games AS games
    LEFT JOIN core.sides AS home ON home.game_id = games.game_id AND home.team = games.home
    LEFT JOIN core.sides AS away ON away.game_id = games.game_id AND away.team = games.away;
"""
EACH_SIDE = """
    SELECT game_id, home AS team, home_rest AS rest FROM core.both
    UNION ALL
    SELECT game_id, away, away_rest FROM core.both
    ORDER BY game_id, team
"""
RIGHT = [("1", 10, 100), ("1", 20, 200), ("2", 11, 101), ("2", 21, 201)]


def test_a_view_read_twice_by_one_statement_gives_each_use_its_own_columns(home: Path) -> None:
    paths = scratch_paths(
        home, {"0001_log.sql": LOG_MIGRATION, "0002_sides.sql": "CREATE SCHEMA core;" + TWO_SIDES}
    )
    migrate(paths)
    with visit(paths) as db:
        assert db.execute(EACH_SIDE).fetchall() == RIGHT
    copies.refresh_working_copy(paths)
    with copies.read_copy(paths) as db:
        assert db.execute(EACH_SIDE).fetchall() == RIGHT


def threads_of(db: duckdb.DuckDBPyConnection) -> int:
    [(threads,)] = db.execute("SELECT current_setting('threads')").fetchall()
    return int(threads)


def test_the_tests_give_duckdb_one_thread_and_a_program_without_the_variable_its_own_count(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    copies.refresh_working_copy(paths)
    # tests/conftest.py sets the variable to 1 for the whole run.
    with visit(paths) as db:
        assert threads_of(db) == 1
    with copies.read_copy(paths) as db:
        assert threads_of(db) == 1
    monkeypatch.setenv(connection.THREADS_VARIABLE, "2")
    with visit(paths) as db:
        assert threads_of(db) == 2
    # Without it the count is DuckDB's own, in the test environment too: a deploy's rehearsal runs
    # there, on a copy of the live database.
    monkeypatch.delenv(connection.THREADS_VARIABLE)
    with duckdb.connect() as plain:
        own = threads_of(plain)
    with visit(paths) as db:
        assert threads_of(db) == own
    assert connection.config() is connection.CONFIG


@pytest.mark.parametrize("asked", ["0", "-1", "many", "1.5"])
def test_a_count_of_threads_that_isnt_a_whole_number_of_them_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    monkeypatch.setenv(connection.THREADS_VARIABLE, asked)
    with pytest.raises(DatabaseError, match=r"SWISH_DB_THREADS is .* the number of threads"), visit(paths):
        pass


def test_duckdb_still_needs_its_shared_subplan_step_switched_off() -> None:
    """Left to itself, DuckDB 2.0.0 gives the away team the home team's number. When this test fails,
    DuckDB has put that right, and the setting in swish.db.connection.CONFIG can go."""
    with duckdb.connect() as plain:
        plain.execute("CREATE SCHEMA core")
        plain.execute(TWO_SIDES)
        assert plain.execute(EACH_SIDE).fetchall() == [
            ("1", 10, 100),
            ("1", 20, 100),
            ("2", 11, 101),
            ("2", 21, 101),
        ]


# What goes wrong is told as it went wrong.


def test_the_error_that_ended_a_transaction_is_the_one_raised(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with visit(paths) as db:
        with pytest.raises(ValueError, match="the first thing"), transaction(db):
            # DuckDB has given the transaction up already, so there is nothing to roll back.
            db.rollback()
            raise ValueError("the first thing")
        # The connection goes on working.
        with transaction(db):
            db.execute("CREATE TABLE ref.things (thing_id INTEGER)")
        assert db.execute("SELECT count(*) FROM ref.things").fetchall() == [(0,)]


class _WontClose:
    """A connection whose file can't be closed, as on a disk that has filled up."""

    def __init__(self, real: duckdb.DuckDBPyConnection) -> None:
        self.real = real

    def execute(self, *what: Any) -> duckdb.DuckDBPyConnection:
        return self.real.execute(*what)

    def close(self) -> None:
        self.real.close()
        raise duckdb.IOException("Could not write file: No space left on device")


def test_an_error_in_a_visit_is_not_hidden_by_one_in_closing_the_file(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    monkeypatch.setattr(connection, "SLOW_VISIT_SECONDS", 0.0)
    real = duckdb.connect
    monkeypatch.setattr(duckdb, "connect", lambda *a, **k: _WontClose(real(*a, **k)))

    with pytest.raises(ValueError, match="the first thing"), visit(paths):
        raise ValueError("the first thing")
    with pytest.raises(duckdb.IOException, match="No space left"), visit(paths):
        pass

    # Both are written down, and the turn was given back both times.
    assert len(visit_log.read(paths, datetime.now(EASTERN).date())) == 2
    monkeypatch.undo()
    with visit(paths, timeout=0):
        pass


def test_a_long_wait_for_a_database_that_then_cant_be_opened_is_written_down(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    monkeypatch.setattr(connection, "RECORD_WAIT_SECONDS", 0.0)
    paths.database_file.write_bytes(b"not a database, though it is long enough to be read as one" * 400)

    with pytest.raises((DatabaseError, duckdb.Error)), visit(paths):
        pass

    [note] = visit_log.read(paths, datetime.now(EASTERN).date())
    assert note.waited_seconds >= 0 and note.where is not None


def test_the_lock_file_names_a_program_only_while_it_has_the_database(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with visit(paths):
        assert f"(process {os.getpid()})" in paths.database_lock_file.read_text()
    assert paths.database_lock_file.read_text() == ""

    # A full disk has no room for the name, and the visit goes on without it.
    def full(handle: int, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "write", full)
    with visit(paths) as db:
        assert db.execute("SELECT 1").fetchall() == [(1,)]
