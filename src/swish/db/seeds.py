"""The seed loader: fills lookup tables from the CSV files in database/seeds.

A file is named for its table, such as ref.venues.csv, and its first line names the columns. Loading
replaces every row of the table with the file's rows, so a new value is a one-line change to the file.
All the files load as one transaction: if any row is bad, no table changes.
"""

import csv
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

from swish.common import Paths
from swish.db import queries
from swish.db.connection import transaction
from swish.db.door import visit
from swish.db.errors import SeedError

_FILE_NAME = re.compile(r"([a-z][a-z0-9_]*)\.([a-z][a-z0-9_]*)\.csv")


@dataclass(frozen=True)
class Seed:
    """One file in database/seeds, read and checked but not yet loaded."""

    file: Path
    schema: str
    table: str
    columns: list[str]
    rows: list[list[str | None]]

    @property
    def table_name(self) -> str:
        return f"{self.schema}.{self.table}"


def read_seed(file: Path) -> Seed:
    """Read one seed file. An empty field is read as a missing value."""
    match = _FILE_NAME.fullmatch(file.name)
    if match is None:
        raise SeedError(
            f"{file} isn't named for a table. A seed file is named schema.table.csv, such as ref.venues.csv."
        )
    with file.open(newline="", encoding="utf-8-sig") as handle:
        lines = list(csv.reader(handle))
    if not lines or not any(lines[0]):
        raise SeedError(f"{file} has no header line naming its columns.")
    columns = lines[0]
    if len(set(columns)) != len(columns):
        raise SeedError(f"{file} names a column twice in its header.")
    rows: list[list[str | None]] = []
    for number, line in enumerate(lines[1:], start=2):
        if not line:
            continue
        if len(line) != len(columns):
            raise SeedError(f"{file}, line {number}: has {len(line)} values for {len(columns)} columns.")
        rows.append([value if value != "" else None for value in line])
    return Seed(file=file, schema=match.group(1), table=match.group(2), columns=columns, rows=rows)


def _load(connection: duckdb.DuckDBPyConnection, seed: Seed, *, row_by_row: bool) -> None:
    table_columns = [
        name for (name,) in connection.execute(queries.TABLE_COLUMNS, [seed.schema, seed.table]).fetchall()
    ]
    if not table_columns:
        raise SeedError(f"{seed.file}: the database has no table {seed.table_name}.")
    unknown = [column for column in seed.columns if column not in table_columns]
    if unknown:
        raise SeedError(f"{seed.file}: {seed.table_name} has no column named {', '.join(unknown)}.")
    connection.execute(queries.delete_all_rows(seed.schema, seed.table))
    insert = queries.insert_row(seed.schema, seed.table, seed.columns)
    if not row_by_row:
        if seed.rows:
            connection.executemany(insert, seed.rows)
        return
    for number, row in enumerate(seed.rows, start=2):
        try:
            connection.execute(insert, row)
        except duckdb.Error as error:
            raise SeedError(f"{seed.file}, line {number}: {error}") from error


def load_seeds(paths: Paths) -> list[Seed]:
    """Load every seed file into its table. Returns what was loaded.

    A file's rows go in together, which takes half the time of a statement for each row. When the
    database refuses a row that way it doesn't say which, and nothing has been kept. So the files
    are then loaded again a row at a time, which stops at the row and names its file and line.
    """
    seeds = [read_seed(file) for file in sorted(paths.seeds_dir.glob("*.csv"))]
    if not seeds:
        return []
    with visit(paths) as connection:
        try:
            with transaction(connection):
                for seed in seeds:
                    _load(connection, seed, row_by_row=False)
        except duckdb.Error:
            with transaction(connection):
                for seed in seeds:
                    _load(connection, seed, row_by_row=True)
    return seeds
