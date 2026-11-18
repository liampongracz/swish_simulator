"""The runner applies each numbered file once, in order, and notices when a file or the database changed."""

from pathlib import Path

import pytest

from swish.db import MigrationError, migrate, schema_snapshot, visit
from swish.db.connection import connect
from swish.db.migrations import applied_migrations, read_migrations
from tests.helpers import LOG_MIGRATION, REPO_ROOT, repo_paths, scratch_paths

THINGS = "CREATE TABLE ops.things (thing_id INTEGER PRIMARY KEY, name VARCHAR);"
# The first statement would succeed on its own. The second fails, so neither is kept.
BROKEN = "CREATE TABLE ops.half_made (x INTEGER); CREATE TABLE no_such_schema.t (x INTEGER);"
MORE = "ALTER TABLE ops.things ADD COLUMN colour VARCHAR; CREATE VIEW ops.named AS SELECT * FROM ops.things;"


# The pass condition: an empty database built twice has the same schema.


def test_an_empty_database_built_twice_has_the_same_schema(tmp_path: Path) -> None:
    first = repo_paths(tmp_path / "one")
    second = repo_paths(tmp_path / "two")
    migrate(first)
    migrate(second)
    with visit(first) as db:
        one = schema_snapshot(db)
    with visit(second) as db:
        two = schema_snapshot(db)
    assert one == two
    assert [name for (name,) in one["schemas"]] == sorted(
        ["ops", "ref", "core", "pregame", "market", "model", "output", "api"]
    )
    assert ("ops", "schema_migrations", 1, "version", "INTEGER", False, None) in one["columns"]


def test_applying_one_file_at_a_time_gives_the_same_schema_as_all_at_once(tmp_path: Path) -> None:
    files = {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS, "0003_more.sql": MORE}
    at_once = scratch_paths(tmp_path / "one", files)
    migrate(at_once)

    in_steps = scratch_paths(tmp_path / "two")
    for name, sql in files.items():
        (in_steps.migrations_dir / name).write_text(sql)
        assert [migration.name for migration in migrate(in_steps)] == [name]

    with visit(at_once) as db:
        one = schema_snapshot(db)
    with visit(in_steps) as db:
        two = schema_snapshot(db)
    assert one == two
    assert any(view == "named" for _, view, _ in one["views"])


def test_the_snapshot_notices_a_difference(tmp_path: Path) -> None:
    first = scratch_paths(tmp_path / "one", {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS})
    second = scratch_paths(
        tmp_path / "two",
        {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS.replace("VARCHAR", "INTEGER")},
    )
    migrate(first)
    migrate(second)
    with visit(first) as db:
        one = schema_snapshot(db)
    with visit(second) as db:
        two = schema_snapshot(db)
    assert one != two


# Applying.


def test_each_file_is_applied_once_and_recorded(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS})
    assert [migration.name for migration in migrate(paths)] == ["0001_log.sql", "0002_things.sql"]
    assert migrate(paths) == []
    with visit(paths) as db:
        applied = applied_migrations(db)
    assert [(row.version, row.name) for row in applied] == [(1, "0001_log.sql"), (2, "0002_things.sql")]
    assert [row.checksum for row in applied] == [m.checksum for m in read_migrations(paths.migrations_dir)]
    assert all(row.applied_at.tzinfo is not None for row in applied)


def test_a_new_file_is_the_only_one_applied(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION})
    migrate(paths)
    (paths.migrations_dir / "0002_things.sql").write_text(THINGS)
    assert [migration.name for migration in migrate(paths)] == ["0002_things.sql"]


def test_a_failing_file_keeps_nothing_and_stops_the_run(home: Path) -> None:
    paths = scratch_paths(
        home,
        {
            "0001_log.sql": LOG_MIGRATION,
            "0002_broken.sql": BROKEN,
            "0003_things.sql": THINGS,
        },
    )
    with pytest.raises(MigrationError, match=r"0002_broken\.sql failed and nothing from it was kept"):
        migrate(paths)
    with connect(paths) as db:
        assert [row.name for row in applied_migrations(db)] == ["0001_log.sql"]
        tables = db.execute("SELECT table_name FROM duckdb_tables() WHERE schema_name = 'ops'").fetchall()
    assert tables == [("schema_migrations",)]


def test_a_file_changed_after_it_was_applied_is_refused(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS})
    migrate(paths)
    (paths.migrations_dir / "0002_things.sql").write_text(THINGS + "\n-- a small tidy-up\n")
    with pytest.raises(MigrationError, match="changed after it was applied"):
        migrate(paths)
    with pytest.raises(MigrationError, match="changed after it was applied"), visit(paths):
        pass


def test_a_renamed_file_is_refused(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS})
    migrate(paths)
    (paths.migrations_dir / "0002_things.sql").rename(paths.migrations_dir / "0002_stuff.sql")
    with pytest.raises(MigrationError, match="changed after it was applied"):
        migrate(paths)


def test_a_database_newer_than_the_code_is_refused(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS})
    migrate(paths)
    (paths.migrations_dir / "0002_things.sql").unlink()
    with pytest.raises(MigrationError, match="newer than this code"):
        migrate(paths)
    with pytest.raises(MigrationError, match="newer than this code"), visit(paths):
        pass


# The files.


@pytest.mark.parametrize("name", ["1_log.sql", "0001-log.sql", "0001_Log.sql", "log.sql", "0001_.sql"])
def test_a_badly_named_file_is_refused(home: Path, name: str) -> None:
    paths = scratch_paths(home, {name: LOG_MIGRATION})
    with pytest.raises(MigrationError, match="isn't named like a migration"):
        read_migrations(paths.migrations_dir)


def test_a_gap_in_the_numbers_is_refused(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0003_things.sql": THINGS})
    with pytest.raises(MigrationError, match=r"0003_things\.sql is where 0002 should be"):
        read_migrations(paths.migrations_dir)


def test_a_number_used_twice_is_refused(home: Path) -> None:
    paths = scratch_paths(
        home, {"0001_log.sql": LOG_MIGRATION, "0002_things.sql": THINGS, "0002_other.sql": "CREATE SCHEMA x;"}
    )
    with pytest.raises(MigrationError, match="no number used twice"):
        read_migrations(paths.migrations_dir)


def test_an_empty_file_is_refused(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": "\n  \n"})
    with pytest.raises(MigrationError, match="is empty"):
        read_migrations(paths.migrations_dir)


@pytest.mark.parametrize("statement", ["BEGIN;", "commit;", "  ROLLBACK;", "START TRANSACTION;"])
def test_a_file_that_manages_its_own_transaction_is_refused(home: Path, statement: str) -> None:
    paths = scratch_paths(home, {"0001_log.sql": f"{statement}\n{LOG_MIGRATION}"})
    with pytest.raises(MigrationError, match="starts or ends a transaction"):
        read_migrations(paths.migrations_dir)


def test_the_repositorys_own_migrations_are_well_formed() -> None:
    migrations = read_migrations(REPO_ROOT / "database" / "migrations")
    assert migrations[0].name == "0001_create_schemas.sql"
