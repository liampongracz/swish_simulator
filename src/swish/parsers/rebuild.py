"""The full rebuild: every table the parsers fill, emptied and loaded again from the archive.

The ref, core, pregame and market schemas hold nothing that isn't in the archive or the seed files.
``empty`` deletes every row of their tables but the seeded ones, and puts every file a parser has read
back on its work list. The parsers then load everything again, as on a first load.

``states`` takes each table's number of rows and a fingerprint of its values before and after, and
``differences`` compares them and names the columns whose values changed. The same files and the same
parser versions must give the same rows, so a rebuild that changes a table has found a parser whose
rows depend on something else: the order the files arrived in, or what was loaded at the time. The time
a row was loaded is left out of the fingerprint, since it is the one value that must differ.

One value does depend on the clock: an odds snapshot is a game's close only once the game has started
(``swish.parsers.builders.snapshot_labels``). So the rebuild command labels the snapshots as of the
time it began, both before it takes the first fingerprints and when it loads the odds again.
"""

from collections.abc import Collection
from dataclasses import dataclass, field

import duckdb

from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries

# The column that says when a row was loaded, which a rebuild changes on every row.
LOADED_AT = "loaded_at"


@dataclass(frozen=True)
class TableState:
    """One table at one moment."""

    rows: int
    # Worked out from every value but the load times. None for a table with no rows.
    fingerprint: str | None
    # The same for each column by itself, by the column's name.
    columns: dict[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Emptied:
    """What ``empty`` did."""

    tables: int
    rows: int
    # The files put back on a work list.
    files: int


def seeded_tables(paths: Paths) -> set[str]:
    """The tables that are loaded from the seed files, as schema.table."""
    return {file.name.removesuffix(".csv") for file in paths.seeds_dir.glob("*.csv")}


def _built(db: duckdb.DuckDBPyConnection, seeded: Collection[str]) -> list[tuple[str, str]]:
    """The tables the parsers and builders fill."""
    found = db.execute(queries.BUILT_TABLES).fetchall()
    return [(schema, table) for schema, table in found if f"{schema}.{table}" not in seeded]


def states(paths: Paths) -> dict[str, TableState]:
    """Every table the parsers and builders fill, as it stands."""
    found = {}
    with visit(paths) as db:
        for schema, table in _built(db, seeded_tables(paths)):
            columns = [name for (name,) in db.execute(queries.TABLE_COLUMNS, [schema, table]).fetchall()]
            compared = [name for name in columns if name != LOADED_AT]
            [(rows, fingerprint, *each)] = db.execute(
                queries.table_fingerprint(schema, table, compared)
            ).fetchall()
            found[f"{schema}.{table}"] = TableState(
                int(rows), fingerprint, dict(zip(compared, each, strict=True))
            )
    return found


def empty(paths: Paths) -> Emptied:
    """Delete every row the parsers and builders wrote, and put every file they read back on its work
    list. The seeded tables and the ops, model and output schemas are left as they are."""
    rows = 0
    with visit(paths) as db, transaction(db):
        tables = _built(db, seeded_tables(paths))
        for schema, table in tables:
            [(deleted,)] = db.execute(queries.delete_rows(schema, table)).fetchall()
            rows += int(deleted)
        [(files,)] = db.execute(queries.RESET_MARKS).fetchall()
    return Emptied(len(tables), rows, int(files))


def differences(before: dict[str, TableState], after: dict[str, TableState]) -> list[str]:
    """One line for each table a rebuild left different from what it was. Empty when every table came
    back with the same rows."""
    found = []
    for name in sorted(before.keys() | after.keys()):
        was, now = before.get(name), after.get(name)
        if was is None or now is None:
            continue
        if was.rows != now.rows:
            found.append(f"{name} had {was.rows:,} rows and has {now.rows:,}.")
        elif was.fingerprint != now.fingerprint:
            changed = [column for column, value in was.columns.items() if now.columns.get(column) != value]
            found.append(f"{name} has the same number of rows, with {_changed(changed)}.")
    return found


def _changed(columns: list[str]) -> str:
    """What is different in a table whose rows changed, given the columns whose values did."""
    if not columns:
        # The values of each column are the ones it had, so they are on other rows.
        return "the same values in each column put together in other rows"
    if len(columns) == 1:
        return f"different values in the column {columns[0]}"
    return f"different values in the columns {', '.join(columns[:-1])} and {columns[-1]}"
