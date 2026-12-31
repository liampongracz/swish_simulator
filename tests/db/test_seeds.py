"""The seed loader replaces each lookup table's rows with its file's rows, all files or none."""

from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import SeedError, load_seeds, migrate, visit
from tests.helpers import LOG_MIGRATION, scratch_paths

TABLES = """
CREATE SCHEMA ref;
CREATE TABLE ref.venues (
    venue_id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, elevation_ft INTEGER, opened DATE, is_active BOOLEAN,
    latitude DOUBLE
);
CREATE TABLE ref.codes (code_type VARCHAR, code VARCHAR, label VARCHAR, PRIMARY KEY (code_type, code));
"""
VENUES = (
    "venue_id,name,elevation_ft,opened,is_active,latitude\n"
    '1,"Ball Arena, Denver",5280,1999-10-01,true,39.7487\n'
    "2,TD Garden,,,false,\n"
)
CODES = "code_type,code,label\ninjury_status,out,Out\ninjury_status,questionable,Questionable\n"


def seeded(home: Path, seeds: dict[str, str]) -> Paths:
    paths = scratch_paths(home, {"0001_log.sql": LOG_MIGRATION, "0002_tables.sql": TABLES}, seeds)
    migrate(paths)
    return paths


def rows(paths: Paths, table: str) -> list[tuple[object, ...]]:
    with visit(paths) as db:
        return db.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall()


def test_each_file_fills_its_table_with_typed_values(home: Path) -> None:
    paths = seeded(home, {"ref.venues.csv": VENUES, "ref.codes.csv": CODES})
    loaded = load_seeds(paths)
    assert [(seed.table_name, len(seed.rows)) for seed in loaded] == [("ref.codes", 2), ("ref.venues", 2)]
    assert rows(paths, "ref.venues") == [
        (1, "Ball Arena, Denver", 5280, date(1999, 10, 1), True, 39.7487),
        (2, "TD Garden", None, None, False, None),
    ]
    assert len(rows(paths, "ref.codes")) == 2


def test_loading_again_replaces_the_rows(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": CODES})
    load_seeds(paths)
    load_seeds(paths)
    assert len(rows(paths, "ref.codes")) == 2
    (paths.seeds_dir / "ref.codes.csv").write_text("code_type,code,label\ninjury_status,doubtful,Doubtful\n")
    load_seeds(paths)
    assert rows(paths, "ref.codes") == [("injury_status", "doubtful", "Doubtful")]


def test_a_file_may_leave_out_a_column(home: Path) -> None:
    paths = seeded(home, {"ref.venues.csv": "name,venue_id\nTD Garden,2\n"})
    load_seeds(paths)
    assert rows(paths, "ref.venues") == [(2, "TD Garden", None, None, None, None)]


def test_no_seed_files_loads_nothing(home: Path) -> None:
    assert load_seeds(seeded(home, {})) == []


def test_one_bad_row_changes_no_table(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": CODES, "ref.venues.csv": VENUES})
    load_seeds(paths)
    (paths.seeds_dir / "ref.codes.csv").write_text("code_type,code,label\ninjury_status,probable,Probable\n")
    (paths.seeds_dir / "ref.venues.csv").write_text(VENUES + "three,Chase Center,,,true,\n")
    with pytest.raises(SeedError, match=r"ref\.venues\.csv, line 4"):
        load_seeds(paths)
    assert len(rows(paths, "ref.venues")) == 2
    assert [code for _, code, _ in rows(paths, "ref.codes")] == ["out", "questionable"]


def test_the_line_named_is_the_one_in_the_file(home: Path) -> None:
    """A blank line and a value with a line break in it move the rows after them down the file."""
    head = 'venue_id,name\n1,"Ball Arena,\nDenver"\n\n2,TD Garden\n'
    paths = seeded(home, {"ref.venues.csv": head + "three,Chase Center\n"})
    with pytest.raises(SeedError, match=r"ref\.venues\.csv, line 6: "):
        load_seeds(paths)
    (paths.seeds_dir / "ref.venues.csv").write_text(head + "3\n")
    with pytest.raises(SeedError, match=r"ref\.venues\.csv, line 6: has 1 values for 2 columns"):
        load_seeds(paths)
    (paths.seeds_dir / "ref.venues.csv").write_text(head)
    load_seeds(paths)
    assert [row[:2] for row in rows(paths, "ref.venues")] == [(1, "Ball Arena,\nDenver"), (2, "TD Garden")]


def test_rows_that_another_table_needs_name_the_file_that_would_replace_them(home: Path) -> None:
    paths = seeded(home, {"ref.venues.csv": VENUES})
    load_seeds(paths)
    with visit(paths) as db:
        db.execute("CREATE TABLE ref.games (venue_id INTEGER REFERENCES ref.venues (venue_id))")
        db.execute("INSERT INTO ref.games VALUES (1)")
    with pytest.raises(
        SeedError, match=r"ref\.venues\.csv: the rows ref\.venues has now can't be replaced: "
    ):
        load_seeds(paths)
    assert len(rows(paths, "ref.venues")) == 2


def test_a_repeated_key_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": CODES + "injury_status,out,Out again\n"})
    with pytest.raises(SeedError, match="line 4"):
        load_seeds(paths)


def test_a_missing_required_value_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.venues.csv": "venue_id,name\n3,\n"})
    with pytest.raises(SeedError, match="line 2"):
        load_seeds(paths)


def test_a_column_the_table_lacks_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": "code_type,code,lable\ninjury_status,out,Out\n"})
    with pytest.raises(SeedError, match=r"ref\.codes has no column named lable"):
        load_seeds(paths)


def test_a_file_for_a_table_that_does_not_exist_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.arenas.csv": "arena_id\n1\n"})
    with pytest.raises(SeedError, match=r"no table ref\.arenas"):
        load_seeds(paths)


@pytest.mark.parametrize("name", ["venues.csv", "ref.Venues.csv", "ref.venues.extra.csv", "ref venues.csv"])
def test_a_badly_named_file_is_refused(home: Path, name: str) -> None:
    paths = seeded(home, {name: VENUES})
    with pytest.raises(SeedError, match="isn't named for a table"):
        load_seeds(paths)


def test_a_line_with_the_wrong_number_of_values_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": CODES + "injury_status,out\n"})
    with pytest.raises(SeedError, match="line 4: has 2 values for 3 columns"):
        load_seeds(paths)


def test_a_file_with_no_header_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": ""})
    with pytest.raises(SeedError, match="no header line"):
        load_seeds(paths)


def test_a_header_that_repeats_a_column_is_refused(home: Path) -> None:
    paths = seeded(home, {"ref.codes.csv": "code,code,label\na,b,c\n"})
    with pytest.raises(SeedError, match="names a column twice"):
        load_seeds(paths)


def test_a_header_with_an_unsafe_name_is_refused(home: Path) -> None:
    paths = seeded(
        home, {"ref.codes.csv": 'code_type,"code"") VALUES (1); DROP TABLE ref.venues; --",label\na,b,c\n'}
    )
    with pytest.raises(SeedError, match="has no column named"):
        load_seeds(paths)
    assert rows(paths, "ref.venues") == []
