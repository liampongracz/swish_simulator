"""The weekly export of the tables that can't be rebuilt, and bringing one back into a new database."""

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from swish.common import Paths
from swish.db import (
    ExportError,
    built_from_the_archive,
    differences,
    export_schemas,
    exports,
    import_schemas,
    load_seeds,
    migrate,
    newest_export,
    queries,
    read_export,
    transaction,
    visit,
)
from tests.helpers import repo_paths

NOW = datetime(2026, 11, 16, 11, 30, tzinfo=UTC)
ADD_RUN = """
    INSERT INTO ops.health_checks (check_date, item, status, value, message, computed_at)
    VALUES (?, ?, 'ok', ?, NULL, ?)
"""


def database(home: Path, rows: int = 3) -> Paths:
    """A database with its seed tables loaded and a few rows in one ops table."""
    paths = repo_paths(home)
    migrate(paths)
    load_seeds(paths)
    with visit(paths) as db, transaction(db):
        for number in range(rows):
            db.execute(ADD_RUN, [f"2026-11-{number + 1:02d}", "disk", json.dumps({"free_gb": number}), NOW])
    return paths


def test_an_export_holds_the_ops_tables_and_notes_every_table(home: Path) -> None:
    paths = database(home)
    folder = paths.exports / "2026-11-16"

    made = export_schemas(paths, folder, NOW, "0123abc")

    by_name = {table.name: table for table in made.tables}
    assert by_name["ops.health_checks"].rows == 3
    assert by_name["ops.health_checks"].file == "ops.health_checks.parquet"
    # The seed tables can be rebuilt, so they are noted and not exported.
    assert by_name["market.books"].rows > 0 and by_name["market.books"].file is None
    assert sorted(file.name for file in folder.iterdir()) == sorted(
        ["manifest.json", *(f"{table.name}.parquet" for table in made.exported)]
    )
    # The model and output schemas' tables can't be rebuilt either. The model's first is the feature
    # sets, and the pricer's projections and edges are the output's.
    assert {table.schema for table in made.exported} == {"ops", "model", "output"}
    assert by_name["output.market_edges"].file == "output.market_edges.parquet"
    assert by_name["model.feature_sets"].file == "model.feature_sets.parquet"
    assert made.migrations[0][1] == "0001_create_schemas.sql"

    again = read_export(folder)
    assert again == made
    assert differences(paths, made) == []


def test_an_export_brought_into_a_new_database_matches_the_original(home: Path, tmp_path: Path) -> None:
    made = export_schemas(database(home), home / "data" / "test" / "exports" / "2026-11-16", NOW)
    second = repo_paths(tmp_path / "second")
    migrate(second)
    load_seeds(second)
    assert differences(second, made) == [
        "ops.health_checks has 0 rows here and had 3 in the original.",
        "ops.schema_migrations has the same number of rows as the original, with different values.",
    ]

    import_schemas(second, made)

    assert differences(second, made) == []
    # Bringing it in twice changes nothing.
    import_schemas(second, made)
    assert differences(second, made) == []

    with visit(second) as db, transaction(db):
        db.execute("UPDATE ops.health_checks SET status = 'warn' WHERE check_date = DATE '2026-11-02'")
        db.execute("DELETE FROM market.books WHERE book_key = (SELECT min(book_key) FROM market.books)")
    [books] = [table.rows for table in made.tables if table.name == "market.books"]
    assert differences(second, made) == [
        f"market.books has {books - 1} rows here and had {books} in the original.",
        "ops.health_checks has the same number of rows as the original, with different values.",
    ]


def test_values_and_tables_that_are_easily_lost_come_back_as_they_were(home: Path, tmp_path: Path) -> None:
    """Lists, numbers that aren't numbers, and a table whose index is worked out from its columns."""
    first, second = database(home), repo_paths(tmp_path / "second")
    migrate(second)
    load_seeds(second)
    for paths in (first, second):
        with visit(paths) as db, transaction(db):
            db.execute(
                "CREATE TABLE output.odd (id INTEGER, players BIGINT[], share DOUBLE, seen_at TIMESTAMPTZ, "
                "word VARCHAR)"
            )
            db.execute("CREATE UNIQUE INDEX odd_words ON output.odd (id, (coalesce(word, '')))")
    with visit(first) as db, transaction(db):
        db.execute(
            "INSERT INTO output.odd VALUES "
            "(1, [9007199254740993, NULL], 'nan', '2026-11-01 05:30:00+00', NULL), "
            "(1, [], '-inf', '2026-11-01 06:30:00+00', ''' ; \u00e9'), "
            "(2, NULL, -0.0, NULL, 'x')"
        )
        rows = db.execute("SELECT * FROM output.odd ORDER BY ALL").fetchall()
    made = export_schemas(first, first.exports / "2026-11-16", NOW)
    assert differences(first, made) == []

    for _ in range(2):  # The second time there are rows to replace, which the index already has.
        import_schemas(second, made)
        assert differences(second, made) == []
        with visit(second) as db:
            assert repr(db.execute("SELECT * FROM output.odd ORDER BY ALL").fetchall()) == repr(rows)


def test_an_export_from_another_set_of_migrations_is_turned_down(home: Path, tmp_path: Path) -> None:
    folder = home / "data" / "test" / "exports" / "2026-11-16"
    export_schemas(database(home), folder, NOW, "0123abc")
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["migrations"] = manifest["migrations"][:-1]
    (folder / "manifest.json").write_text(json.dumps(manifest))
    second = repo_paths(tmp_path / "second")
    migrate(second)

    with pytest.raises(ExportError, match="Use the code the export was made with, commit 0123abc"):
        import_schemas(second, read_export(folder))


def test_an_export_replaces_the_one_in_its_folder_and_the_newest_whole_one_is_found(home: Path) -> None:
    paths = database(home)
    assert newest_export(paths.exports) is None
    first = export_schemas(paths, paths.exports / "2026-11-09", NOW)
    with visit(paths) as db:
        db.execute(ADD_RUN, ["2026-11-10", "disk", "{}", NOW])
    second = export_schemas(paths, paths.exports / "2026-11-16", NOW)
    again = export_schemas(paths, paths.exports / "2026-11-16", NOW)
    assert again == second
    assert sorted(each.name for each in paths.exports.iterdir()) == ["2026-11-09", "2026-11-16"]

    # A folder that was only half written, or lost a file, is passed over.
    (paths.exports / "2026-11-23").mkdir()
    newest = newest_export(paths.exports)
    assert newest is not None and newest.folder.name == "2026-11-16"
    (paths.exports / "2026-11-16" / "ops.health_checks.parquet").unlink()
    with pytest.raises(ExportError, match=r"is missing ops\.health_checks\.parquet"):
        read_export(paths.exports / "2026-11-16")
    newest = newest_export(paths.exports)
    assert newest is not None and newest == first


def test_the_database_is_free_while_an_export_is_written_and_compared(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(home)
    folder = paths.exports / "2026-11-16"
    read = exports.table_states
    visited = 0

    def while_another_writes(connection: duckdb.DuckDBPyConnection) -> list[exports.TableState]:
        nonlocal visited
        with visit(paths, timeout=0) as db:
            db.execute(ADD_RUN, [f"2026-12-{visited + 1:02d}", "disk", "{}", NOW])
        visited += 1
        return read(connection)

    monkeypatch.setattr(exports, "table_states", while_another_writes)

    made = export_schemas(paths, folder, NOW)
    # What was written meanwhile isn't in the export, and is there when the two are compared.
    assert {table.name: table.rows for table in made.tables}["ops.health_checks"] == 3
    assert differences(paths, made) == ["ops.health_checks has 4 rows here and had 3 in the original."]
    assert visited == 2
    assert not list(paths.db.glob("swish.snapshot.*"))


def test_two_exports_of_one_day_can_be_written_at_once_by_one_program(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(home)
    folder = paths.exports / "2026-11-16"
    read = exports.table_states
    others: list[exports.Export] = []

    def while_another_is_made(connection: duckdb.DuckDBPyConnection) -> list[exports.TableState]:
        monkeypatch.setattr(exports, "table_states", read)
        with ThreadPoolExecutor(1) as pool:
            others.append(pool.submit(export_schemas, paths, folder, NOW, "other").result(timeout=60))
        return read(connection)

    monkeypatch.setattr(exports, "table_states", while_another_is_made)

    made = export_schemas(paths, folder, NOW, "0123abc")

    assert [each.code_commit for each in others] == ["other"]
    assert read_export(folder) == made
    assert [each.name for each in paths.exports.iterdir()] == ["2026-11-16"]


def test_an_export_that_fails_leaves_the_last_one_and_nothing_half_written(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(home)
    folder = paths.exports / "2026-11-16"
    first = export_schemas(paths, folder, NOW)
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait(timeout=30)
    # The process ID comes before the export's own number. An older version of this code gave it none.
    (paths.exports / f".2026-11-09.{gone.pid}.tmp").mkdir()
    (paths.exports / f".2026-11-09.{gone.pid}.{os.getppid()}.tmp").mkdir()
    being_written = paths.exports / f".2026-11-16.{os.getppid()}.{gone.pid}.tmp"
    being_written.mkdir()

    with monkeypatch.context() as patched:
        patched.setattr(queries, "export_table", lambda *_: "SELECT no_such_column")
        with pytest.raises(duckdb.Error):
            export_schemas(paths, folder, NOW)

    assert read_export(folder) == first
    # The half-written export of a program that has gone is deleted, and one still being written is not.
    assert sorted(each.name for each in paths.exports.iterdir()) == [being_written.name, "2026-11-16"]


def test_only_an_export_in_its_place_or_the_one_it_was_to_replace_is_the_newest(home: Path) -> None:
    paths = database(home)
    older = export_schemas(paths, paths.exports / "2026-11-09", NOW)
    whole = export_schemas(paths, paths.exports / "2026-11-16", NOW)

    # Whole as they are, these are under names no finished export has.
    for name in ("2026-11-16.new", ".2026-11-16.1.tmp", "20261123", "zz"):
        shutil.copytree(whole.folder, paths.exports / name)
    assert newest_export(paths.exports) == whole

    # Stopped just after the new one was put in place, and then just before.
    shutil.copytree(older.folder, paths.exports / "2026-11-16.old")
    assert newest_export(paths.exports) == whole
    shutil.rmtree(whole.folder)
    newest = newest_export(paths.exports)
    assert newest is not None and newest.folder.name == "2026-11-16.old"
    export_schemas(paths, whole.folder, NOW)
    assert not (paths.exports / "2026-11-16.old").exists()


def test_a_table_built_from_the_archive_is_set_apart_and_not_called_a_difference(
    home: Path, tmp_path: Path
) -> None:
    made = export_schemas(database(home), home / "data" / "test" / "exports" / "2026-11-16", NOW)
    second = repo_paths(tmp_path / "second")
    migrate(second)
    import_schemas(second, made)
    # No seed file was loaded here, so the seeded tables stand in for tables the parsers build.
    rows = {table.name: table.rows for table in made.tables if table.file is None and table.rows}
    names = sorted(rows)
    assert {"market.books", "market.markets", "ref.coach_spells"} <= set(names)

    assert differences(second, made) == [
        f"{name} has 0 rows here and had {rows[name]} in the original." for name in names
    ]
    assert differences(second, made, seeded={"market.books"}) == [
        f"market.books has 0 rows here and had {rows['market.books']} in the original."
    ]
    assert differences(second, made, seeded=set()) == []
    assert [table.name for table in built_from_the_archive(made, set())] == names
    assert built_from_the_archive(made, set(names)) == []

    # A table that is missing altogether is a difference whichever kind it is.
    with visit(second) as db, transaction(db):
        db.execute("DROP TABLE market.markets")
    assert differences(second, made, seeded=set()) == ["market.markets is missing here."]
