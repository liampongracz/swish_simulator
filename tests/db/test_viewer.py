"""A person looks at a copy of the database, so a viewer can never hold up a job."""

import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from swish.db import (
    DatabaseError,
    connection,
    migrate,
    open_viewer,
    queries,
    schema_snapshot,
    viewing_copy,
    visit,
)
from tests.helpers import repo_paths


@pytest.fixture
def no_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for DuckDB's ui extension, which a test must not download or start."""
    monkeypatch.setattr(queries, "INSTALL_UI", "SELECT 'install'")
    monkeypatch.setattr(queries, "LOAD_UI", "SELECT 'load'")
    monkeypatch.setattr(queries, "START_UI", "SELECT 'start'")


def test_the_copy_holds_what_the_database_holds(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with visit(paths) as db:
        db.execute("CREATE TABLE ref.things (thing_id INTEGER)")
        db.execute("INSERT INTO ref.things VALUES (7)")
        expected = schema_snapshot(db)
    with viewing_copy(paths) as file:
        assert file == paths.database_view_file
        with duckdb.connect(str(file), read_only=True) as copy:
            assert schema_snapshot(copy) == expected
            assert copy.execute("SELECT thing_id FROM ref.things").fetchall() == [(7,)]


def test_the_copy_is_removed_when_the_viewer_closes(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with viewing_copy(paths) as file:
        with duckdb.connect(str(file)) as copy:
            copy.execute("CREATE TABLE ref.scribble (note VARCHAR)")
        assert file.is_file()
    assert sorted(path.name for path in paths.db.iterdir()) == [
        "swish.duckdb",
        "swish.duckdb.lock",
        "swish.view.duckdb.lock",
    ]


def test_the_database_can_be_visited_while_the_copy_is_open(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with viewing_copy(paths) as file, duckdb.connect(str(file)) as copy:
        copy.execute("CREATE TABLE ref.scribble (note VARCHAR)")
        with visit(paths) as db:
            db.execute("CREATE TABLE ref.things (thing_id INTEGER)")
            tables = db.execute("SELECT table_name FROM duckdb_tables() WHERE schema_name = 'ref'").fetchall()
    # What was done to the copy never reached the database.
    assert ("things",) in tables and ("scribble",) not in tables


def test_the_copy_is_made_between_visits_and_never_during_one(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with visit(paths), pytest.raises(DatabaseError, match="already open"), viewing_copy(paths):
        pass
    assert not paths.database_view_file.exists()


def test_the_copy_includes_changes_a_stopped_program_left_behind(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    # A program that is killed after a commit leaves the change in DuckDB's log beside the database.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import duckdb, os, sys\n"
            "connection = duckdb.connect(sys.argv[1])\n"
            "connection.execute('CREATE TABLE ref.things (thing_id INTEGER)')\n"
            "connection.execute('INSERT INTO ref.things VALUES (7)')\n"
            "os._exit(0)\n",
            str(paths.database_file),
        ],
        check=True,
    )
    assert paths.database_file.with_name("swish.duckdb.wal").is_file()
    with viewing_copy(paths) as file, duckdb.connect(str(file)) as copy:
        assert copy.execute("SELECT thing_id FROM ref.things").fetchall() == [(7,)]


def test_a_second_viewer_is_refused_while_the_first_is_open(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with viewing_copy(paths) as file:
        with pytest.raises(DatabaseError, match="A viewer is already open"), viewing_copy(paths):
            pass
        assert file.is_file()  # The refused viewer left the first one's copy alone.
    with viewing_copy(paths):
        pass


def test_there_is_nothing_to_view_before_the_first_migration(home: Path) -> None:
    with pytest.raises(DatabaseError, match="swish db migrate"), viewing_copy(repo_paths(home)):
        pass


@pytest.mark.usefixtures("no_download")
def test_the_viewer_holds_a_copy_while_it_is_open_and_removes_it_after(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    with open_viewer(paths) as file:
        assert file == paths.database_view_file
        assert file.is_file()
        with visit(paths):  # The database itself stays free for jobs.
            pass
        # It is opened as swish opens every database. DuckDB refuses a second connection to a file it has
        # open if that one is set up in another way.
        duckdb.connect(str(file), config=connection.config()).close()
    assert not paths.database_view_file.exists()


@pytest.mark.usefixtures("no_download")
def test_a_viewer_that_cannot_start_says_why_and_leaves_no_copy(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    monkeypatch.setattr(queries, "START_UI", "CALL no_such_function()")
    with pytest.raises(DatabaseError, match="couldn't start"), open_viewer(paths):
        pass
    monkeypatch.setattr(queries, "LOAD_UI", "LOAD no_such_extension")
    with pytest.raises(DatabaseError, match="ui extension"), open_viewer(paths):
        pass
    assert not paths.database_view_file.exists()
