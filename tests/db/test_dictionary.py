"""The data dictionary describes every table and column, and the check fails when one is missing."""

from pathlib import Path

import pytest

from swish.db import DictionaryError, check_dictionary, migrate, read_dictionary, visit
from tests.helpers import LOG_MIGRATION, REPO_ROOT, repo_paths, scratch_paths

LOG_ENTRY = """
[ops.schema_migrations]
about = "One row per applied migration."
key = ["version"]

[ops.schema_migrations.columns]
version = "Number from the migration file name"
name = "File name"
checksum = "Hash of the file"
applied_at = "When it ran"
"""
THINGS = "CREATE TABLE ops.things (thing_id INTEGER PRIMARY KEY, name VARCHAR);"
THINGS_ENTRY = """
[ops.things]
about = "One row per thing."
key = ["thing_id"]

[ops.things.columns]
thing_id = "Sequential ID"
name = "What it is called"
"""


def problems(home: Path, migrations: dict[str, str], dictionary: str) -> list[str]:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, **migrations})
    paths.data_dictionary_file.write_text(dictionary)
    migrate(paths)
    with visit(paths) as db:
        return check_dictionary(db, read_dictionary(paths.data_dictionary_file))


# The pass condition, on the real files.


def test_every_column_in_the_database_is_in_the_data_dictionary(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    assert paths.data_dictionary_file == REPO_ROOT / "database" / "data_dictionary.toml"
    with visit(paths) as db:
        assert check_dictionary(db, read_dictionary(paths.data_dictionary_file)) == []


# The pass condition: the check fails when a column is undocumented.


def test_an_undocumented_column_fails_the_check(home: Path) -> None:
    found = problems(
        home,
        {"0002_things.sql": THINGS, "0003_colour.sql": "ALTER TABLE ops.things ADD COLUMN colour VARCHAR;"},
        LOG_ENTRY + THINGS_ENTRY,
    )
    assert found == ["ops.things.colour is in the database and not in the data dictionary."]


def test_an_undocumented_table_fails_the_check(home: Path) -> None:
    assert problems(home, {"0002_things.sql": THINGS}, LOG_ENTRY) == [
        "ops.things is in the database and not in the data dictionary."
    ]


def test_an_undocumented_view_fails_the_check(home: Path) -> None:
    found = problems(
        home,
        {
            "0002_things.sql": THINGS
            + "CREATE SCHEMA api; CREATE VIEW api.names AS SELECT name FROM ops.things;"
        },
        LOG_ENTRY + THINGS_ENTRY,
    )
    assert found == ["api.names is in the database and not in the data dictionary."]


def test_a_documented_database_passes(home: Path) -> None:
    assert problems(home, {"0002_things.sql": THINGS}, LOG_ENTRY + THINGS_ENTRY) == []


def test_an_entry_with_no_column_behind_it_fails_the_check(home: Path) -> None:
    assert problems(home, {}, LOG_ENTRY + THINGS_ENTRY) == [
        "ops.things is in the data dictionary and not in the database."
    ]
    stale = THINGS_ENTRY + 'colour = "Its colour"\n'
    assert problems(home / "second", {"0002_things.sql": THINGS}, LOG_ENTRY + stale) == [
        "ops.things.colour is in the data dictionary and not in the database."
    ]


# The file itself.


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (
            '[ops.things]\nkey = ["thing_id"]\n[ops.things.columns]\nthing_id = "ID"\n',
            "needs an `about` line",
        ),
        (
            '[ops.things]\nabout = "A thing."\n[ops.things.columns]\nthing_id = ""\n',
            "thing_id: needs a description",
        ),
        (
            '[ops.things]\nabout = "A thing."\nkey = ["id"]\n[ops.things.columns]\nthing_id = "ID"\n',
            "key names id",
        ),
        (
            '[ops.things]\nabout = "A thing."\nnotes = "x"\n[ops.things.columns]\nthing_id = "ID"\n',
            "has notes",
        ),
        ('[ops]\nthings = "a table"\n', "must be a table with about"),
        ("[ops.things\n", "can't be read as TOML"),
    ],
)
def test_a_malformed_dictionary_is_refused(tmp_path: Path, entry: str, message: str) -> None:
    file = tmp_path / "data_dictionary.toml"
    file.write_text(entry)
    with pytest.raises(DictionaryError, match=message):
        read_dictionary(file)
