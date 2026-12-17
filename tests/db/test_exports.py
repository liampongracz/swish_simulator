"""The weekly export of the tables that can't be rebuilt, and bringing one back into a new database."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import (
    ExportError,
    built_from_the_archive,
    differences,
    export_schemas,
    import_schemas,
    load_seeds,
    migrate,
    newest_export,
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
    assert again == second and not (paths.exports / "2026-11-16.new").exists()

    # A folder that was only half written, or lost a file, is passed over.
    (paths.exports / "2026-11-23").mkdir()
    newest = newest_export(paths.exports)
    assert newest is not None and newest.folder.name == "2026-11-16"
    (paths.exports / "2026-11-16" / "ops.health_checks.parquet").unlink()
    with pytest.raises(ExportError, match=r"is missing ops\.health_checks\.parquet"):
        read_export(paths.exports / "2026-11-16")
    newest = newest_export(paths.exports)
    assert newest is not None and newest == first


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
