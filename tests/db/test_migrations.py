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


def test_a_database_that_never_had_one_in_the_middle_is_refused(home: Path) -> None:
    later = {f"000{number}_t{number}.sql": f"CREATE TABLE t{number} (n INTEGER);" for number in (2, 3, 4)}
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, **later})
    migrate(paths)
    with connect(paths) as db:
        db.execute("DELETE FROM ops.schema_migrations WHERE version IN (2, 4)")

    wanted = "has had 0003_t3.sql applied and never 0002_t2.sql"
    with pytest.raises(MigrationError, match=wanted):
        migrate(paths)
    with pytest.raises(MigrationError, match=wanted), visit(paths):
        pass


def test_an_empty_file_is_refused(home: Path) -> None:
    paths = scratch_paths(home, {"0001_log.sql": "\n  \n"})
    with pytest.raises(MigrationError, match="is empty"):
        read_migrations(paths.migrations_dir)


@pytest.mark.parametrize(
    "statement",
    [
        "BEGIN;",
        "commit;",
        "  ROLLBACK;",
        "START TRANSACTION;",
        "SELECT 1; COMMIT;",
        "SELECT 1;end;",
        "SELECT ';' ; -- done\n ABORT;",
        "/* all of it */ BEGIN;",
    ],
)
def test_a_file_that_manages_its_own_transaction_is_refused(home: Path, statement: str) -> None:
    paths = scratch_paths(home, {"0001_log.sql": f"{statement}\n{LOG_MIGRATION}"})
    with pytest.raises(MigrationError, match="starts or ends a transaction"):
        read_migrations(paths.migrations_dir)


def test_a_word_that_only_looks_like_a_transactions_is_let_through(home: Path) -> None:
    text = """
        -- BEGIN with the log.
        CREATE VIEW ops.words AS
        SELECT CASE WHEN true THEN '; COMMIT;'
        END AS said, 'it''s; END' AS "; ROLLBACK";
        /* ; ABORT; */
        CREATE TABLE ops.ends (
            begin_at INTEGER,
            end_at INTEGER
        );
    """
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0002_words.sql": text})
    assert len(migrate(paths)) == 2


def test_the_repositorys_own_migrations_are_well_formed() -> None:
    migrations = read_migrations(REPO_ROOT / "database" / "migrations")
    assert migrations[0].name == "0001_create_schemas.sql"


# Corrections to what is in the database.

_TEAM_LINE = """
    INSERT INTO core.team_games (
        game_id, team_id, opponent_team_id, is_home, source, source_file_id, parser_version, loaded_at
    )
    VALUES (?, ?, ?, ?, 'nba_schedule', 1, 1, now())
"""
_POSSESSION = """
    INSERT INTO core.possessions (
        possession_id, game_id, stint_id, period, start_seconds, end_seconds, offense_team_id,
        defense_team_id, start_type, end_type, points, fga, fg3a, fta, oreb, tov, start_margin,
        is_defense_in_bonus, source, source_file_id, parser_version, loaded_at
    )
    VALUES (
        ?, ?, 's', 1, 0, 10, ?, ?, 'dead_ball', 'made_fg', 2, 1, 0, 0, 0, 0, 0, false, 'nba_live', 2, 1, now()
    )
"""


def test_the_games_loaded_before_the_loader_counted_possessions_have_them_counted(home: Path) -> None:
    files = read_migrations(REPO_ROOT / "database" / "migrations")
    counting = next(migration for migration in files if migration.name == "0019_count_team_possessions.sql")
    before = {migration.name: migration.sql for migration in files if migration.version < counting.version}
    paths = scratch_paths(home, before)
    migrate(paths)
    with connect(paths) as db:
        # One game with its events, three possessions for the home team and two for the away, and one
        # without, as a game held at the box score test is.
        for game_id, home_team, away_team in (("g1", 1, 2), ("g2", 3, 4)):
            db.execute(_TEAM_LINE, [game_id, home_team, away_team, True])
            db.execute(_TEAM_LINE, [game_id, away_team, home_team, False])
        for number, offense in enumerate((1, 2, 1, 2, 1)):
            db.execute(_POSSESSION, [f"g1-{number}", "g1", offense, 3 - offense])

    (paths.migrations_dir / counting.name).write_text(counting.sql)
    assert [migration.name for migration in migrate(paths)] == [counting.name]

    with connect(paths) as db:
        counted = db.execute(
            "SELECT game_id, team_id, possessions FROM core.team_games ORDER BY game_id, team_id"
        ).fetchall()
    assert counted == [("g1", 1, 3), ("g1", 2, 2), ("g2", 3, None), ("g2", 4, None)]
