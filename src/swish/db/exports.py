"""The weekly export of the schemas that can't be rebuilt, and bringing one back.

Most of the database can be built again from the raw archive and the seed files. The ops, model and
output schemas can't: they hold what the system did and decided. Once a week every table in them is
written to a Parquet file, and the backup step copies the files beside its copy of the archive.

An export also notes, for every table in the database, how many rows it had and a fingerprint of
their values, all read in the same moment as the files were written. A database rebuilt from a backup
is compared with that note, which is how a restore is known to match the original.
"""

import itertools
import json
import os
import re
import shutil
from collections.abc import Collection
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

import duckdb

from swish.common import Paths, files, is_running
from swish.db import queries
from swish.db.connection import transaction
from swish.db.copies import read_snapshot
from swish.db.door import visit
from swish.db.errors import DatabaseError
from swish.db.migrations import applied_migrations

# The schemas the archive and the seed files can't give back.
EXPORTED_SCHEMAS = ("ops", "model", "output")
MANIFEST = "manifest.json"
# The folder an export is written in until it is whole, by the program that writes it. One made before
# each had a number of its own ends in the process ID.
_STAGED = re.compile(r"\..+?\.(?P<pid>\d+)\.(?:\d+\.)?tmp")
# The number of each export this program makes.
_numbers = itertools.count(1)


class ExportError(DatabaseError):
    """An export can't be made, read or brought back."""


@dataclass(frozen=True)
class TableState:
    """One table as it stood when an export was made."""

    schema: str
    table: str
    rows: int
    # Worked out from every value in the table. None for a table with no rows.
    fingerprint: str | None
    # The file the table was written to, beside the manifest. None for a table that can be rebuilt.
    file: str | None = None

    @property
    def name(self) -> str:
        return f"{self.schema}.{self.table}"


@dataclass(frozen=True)
class Export:
    """One export: where it is, when it was made, and every table's state at that moment."""

    folder: Path
    exported_at: datetime
    code_commit: str | None
    # The migrations the database had, as version, name and checksum.
    migrations: list[tuple[int, str, str]]
    tables: list[TableState]

    @property
    def exported(self) -> list[TableState]:
        return [table for table in self.tables if table.file is not None]


def table_states(connection: duckdb.DuckDBPyConnection) -> list[TableState]:
    """Every table in the database, with its number of rows and its fingerprint."""
    states = []
    for schema, table in connection.execute(queries.TABLES).fetchall():
        rows, fingerprint = connection.execute(queries.fingerprint(schema, table)).fetchall()[0]
        states.append(TableState(schema, table, rows, fingerprint))
    return states


def _clear_left_over(folder: Path) -> None:
    """Delete the half-written exports of programs that were stopped."""
    for each in folder.glob(".*.tmp"):
        name = _STAGED.fullmatch(each.name)
        if name is not None and not is_running(int(name["pid"])):
            shutil.rmtree(each, ignore_errors=True)


def export_schemas(paths: Paths, folder: Path, now: datetime, code_commit: str | None = None) -> Export:
    """Write every table of the ops, model and output schemas to ``folder``, with a manifest.

    Every table is read from one snapshot of the database, so the files and the fingerprints are of the
    same moment. Reading them all takes a while, and nobody waits for the database meanwhile. The folder
    is written under another name and renamed when it is whole. An export already there is replaced, and
    stays until then.
    """
    paths.writable(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    _clear_left_over(folder.parent)
    staged = folder.with_name(f".{folder.name}.{os.getpid()}.{next(_numbers)}.tmp")
    staged.mkdir()
    try:
        tables = []
        with read_snapshot(paths) as connection:
            migrations = [(row.version, row.name, row.checksum) for row in applied_migrations(connection)]
            for state in table_states(connection):
                if state.schema in EXPORTED_SCHEMAS:
                    name = f"{state.name}.parquet"
                    connection.execute(queries.export_table(state.schema, state.table, str(staged / name)))
                    state = TableState(state.schema, state.table, state.rows, state.fingerprint, name)
                tables.append(state)
        manifest = {
            "exported_at": now.isoformat(),
            "code_commit": code_commit,
            "migrations": migrations,
            "tables": [asdict(table) for table in tables],
        }
        (staged / MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
        files.put_in_place(staged, folder)
    finally:
        shutil.rmtree(staged, ignore_errors=True)
    return Export(folder, now, code_commit, migrations, tables)


def read_export(folder: Path) -> Export:
    """An export as its manifest describes it. Raises if the folder doesn't hold a whole one."""
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        export = Export(
            folder=folder,
            exported_at=datetime.fromisoformat(manifest["exported_at"]),
            code_commit=manifest["code_commit"],
            migrations=[
                (int(version), str(name), str(checksum)) for version, name, checksum in manifest["migrations"]
            ],
            tables=[TableState(**table) for table in manifest["tables"]],
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ExportError(f"{folder} doesn't hold a whole export: {type(error).__name__}: {error}") from error
    missing = [table.file for table in export.exported if not (folder / str(table.file)).is_file()]
    if missing:
        raise ExportError(f"{folder} is missing {', '.join(str(file) for file in missing)}.")
    return export


def _filed_under(folder: Path) -> tuple[date, bool] | None:
    """The day an export's folder is named after, and whether it is in its place. False means it was
    moved aside for a new one. None for a folder that isn't an export's, or is still being written."""
    name = folder.name.removesuffix(files.ASIDE)
    try:
        day = date.fromisoformat(name)
    except ValueError:
        return None
    return (day, name == folder.name) if day.isoformat() == name else None


def newest_export(folder: Path) -> Export | None:
    """The newest whole export among the dated folders in ``folder``. None if there is none.

    An export that was moved aside for a new one counts too, after the new one. It is the only one of
    its day if the program was stopped before the new one was in place.
    """
    if not folder.is_dir():
        return None
    found = [(day, each) for each in folder.iterdir() if each.is_dir() and (day := _filed_under(each))]
    for _, dated in sorted(found, reverse=True):
        try:
            return read_export(dated)
        except ExportError:
            continue
    return None


def _is_whole(folder: Path) -> bool:
    """Whether a dated folder holds a whole export. One that iCloud Drive has taken off this Mac was whole
    when it was copied, and is not read here, since that would bring it back."""
    if files.count_only_in_icloud(folder):
        return True
    try:
        read_export(folder)
    except ExportError:
        return False
    return True


def delete_old_exports(folder: Path, keep: int) -> int:
    """Delete all but the exports of the newest ``keep`` days in ``folder``. Returns how many went.

    Only a day with a whole export counts, so that broken ones can't push the last good one out. A broken
    one that is newer than the oldest export kept stays for a person to look at. One that was moved aside
    for a new one goes once the new one of its day is whole.
    """
    if not folder.is_dir():
        return 0
    dated = [(*filed, each) for each in folder.iterdir() if each.is_dir() and (filed := _filed_under(each))]
    whole = {(day, in_place) for day, in_place, each in dated if _is_whole(each)}
    days = sorted({day for day, _ in whole}, reverse=True)
    oldest = days[keep - 1] if len(days) >= keep else date.min
    deleted = 0
    for day, in_place, each in dated:
        if day < oldest or (not in_place and (day, True) in whole):
            shutil.rmtree(each)
            deleted += 1
    return deleted


def import_schemas(paths: Paths, export: Export) -> None:
    """Fill this environment's database from an export, replacing what its exported tables hold.

    The database must have had the same migrations as the one the export came from, so that every
    column the files hold has a place to go.
    """
    with visit(paths) as connection, transaction(connection):
        here = [(row.version, row.name, row.checksum) for row in applied_migrations(connection)]
        if here != export.migrations:
            last = export.migrations[-1][1] if export.migrations else "no migration"
            raise ExportError(
                f"The export in {export.folder} was made when the database was at {last}, and this "
                f"code builds it to {here[-1][1]}. Use the code the export was made with"
                + (f", commit {export.code_commit}." if export.code_commit else ".")
            )
        for table in export.exported:
            connection.execute(queries.delete_all_rows(table.schema, table.table))
            connection.execute(
                queries.import_table(table.schema, table.table), [str(export.folder / str(table.file))]
            )


def built_from_the_archive(export: Export, seeded: Collection[str]) -> list[TableState]:
    """The tables that held rows in the original and are in neither the export nor the seed files.
    They are built from the archive's files, so a restore leaves them empty for the parsers to fill."""
    return [
        table for table in export.tables if table.file is None and table.name not in seeded and table.rows
    ]


def differences(paths: Paths, export: Export, seeded: Collection[str] | None = None) -> list[str]:
    """How this environment's database differs from the one an export was made from, as one line for
    each table that differs. Empty when every table has the same rows.

    ``seeded`` names the tables loaded from the seed files. When it is given, only the rows of the
    exported tables and of those are compared: the rest are built from the archive, and a database
    that has just been restored doesn't hold them yet. ``built_from_the_archive`` lists them.
    """
    with read_snapshot(paths) as connection:
        now = {state.name: state for state in table_states(connection)}
    then = {state.name: state for state in export.tables}
    found = []
    for name in sorted(now.keys() | then.keys()):
        ours, theirs = now.get(name), then.get(name)
        if ours is None:
            found.append(f"{name} is missing here.")
        elif theirs is None:
            found.append(f"{name} was not in the original.")
        elif seeded is not None and theirs.file is None and name not in seeded:
            continue
        elif ours.rows != theirs.rows:
            found.append(f"{name} has {ours.rows:,} rows here and had {theirs.rows:,} in the original.")
        elif ours.fingerprint != theirs.fingerprint:
            found.append(f"{name} has the same number of rows as the original, with different values.")
    return found
