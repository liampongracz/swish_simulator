"""The migration runner: applies the numbered SQL files in database/migrations, in order, once each.

Each applied file is recorded in ops.schema_migrations with a hash of its contents. An applied file is
never edited; a correction is a new file.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

from swish.common import Paths
from swish.db import queries
from swish.db.connection import connect, transaction
from swish.db.errors import MigrationError

_FILE_NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")
# What a statement can hold that isn't its own words: comments, text and quoted names.
_NOT_WORDS = re.compile(r"""--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|"(?:[^"]|"")*\"""", re.DOTALL)
# Looked for only where a statement begins, since a CASE ends with END too.
_TRANSACTION_STATEMENT = re.compile(
    r"(?:^|;)\s*(BEGIN|COMMIT|END|ROLLBACK|ABORT|START\s+TRANSACTION)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Migration:
    """One file in database/migrations."""

    version: int
    name: str
    checksum: str
    sql: str


@dataclass(frozen=True)
class AppliedMigration:
    """One row of ops.schema_migrations."""

    version: int
    name: str
    checksum: str
    applied_at: datetime


def read_migrations(folder: Path) -> list[Migration]:
    """Read every migration file, checking the names and that the numbers run 0001, 0002, ... with no gap."""
    migrations: list[Migration] = []
    for file in sorted(folder.glob("*.sql")):
        match = _FILE_NAME.fullmatch(file.name)
        if match is None:
            raise MigrationError(
                f"{file} isn't named like a migration. A name is four digits, an underscore and "
                "lowercase words, such as 0002_add_pulls.sql."
            )
        content = file.read_bytes()
        sql = content.decode("utf-8")
        if not sql.strip():
            raise MigrationError(f"{file} is empty.")
        if _TRANSACTION_STATEMENT.search(_NOT_WORDS.sub(" ", sql)):
            raise MigrationError(
                f"{file} starts or ends a transaction. The runner already applies each file as one."
            )
        migrations.append(
            Migration(
                version=int(match.group(1)),
                name=file.name,
                checksum=hashlib.sha256(content).hexdigest(),
                sql=sql,
            )
        )
    for expected, migration in enumerate(migrations, start=1):
        if migration.version != expected:
            raise MigrationError(
                f"The migrations in {folder} must be numbered 0001, 0002 and so on, with no gap and no "
                f"number used twice. {migration.name} is where {expected:04d} should be."
            )
    return migrations


def applied_migrations(connection: duckdb.DuckDBPyConnection) -> list[AppliedMigration]:
    """The migrations this database has had applied. Empty for a new database."""
    try:
        rows = connection.execute(queries.APPLIED_MIGRATIONS).fetchall()
    except duckdb.CatalogException:
        # A new database has no log yet. Asking for the rows and being told there is no table is far
        # quicker than asking DuckDB to list its tables first, and every visit asks.
        return []
    return [AppliedMigration(*row) for row in rows]


def pending_migrations(migrations: list[Migration], applied: list[AppliedMigration]) -> list[Migration]:
    """The files still to apply. Raises if the files and the database tell different stories."""
    on_disk = {migration.version: migration for migration in migrations}
    for row in applied:
        migration = on_disk.get(row.version)
        if migration is None:
            raise MigrationError(
                f"The database has had {row.name} applied, and this checkout has no such file. "
                "The database is newer than this code."
            )
        if migration.name != row.name or migration.checksum != row.checksum:
            raise MigrationError(
                f"{migration.name} was changed after it was applied to this database "
                f"(it was applied as {row.name}). An applied migration is never edited; "
                "a correction is a new file."
            )
    versions = [row.version for row in applied]
    lacking = sorted(set(range(1, max(versions, default=0) + 1)) - set(versions))
    if lacking:
        names = ", ".join(on_disk[version].name for version in lacking)
        raise MigrationError(
            f"The database has had {applied[-1].name} applied and never {names}, which comes before it. "
            "Migrations are applied in order, so its record of them is damaged. Restore the database from "
            "a backup, or find out what happened to the record before anything else is applied."
        )
    return [migration for migration in migrations if migration.version > len(applied)]


def check_current(connection: duckdb.DuckDBPyConnection, paths: Paths) -> None:
    """Raise unless this database has had exactly this checkout's migrations applied."""
    applied = applied_migrations(connection)
    if not applied:
        raise MigrationError(
            f"The database at {paths.database_file} has no tables yet. Run `swish db migrate`."
        )
    pending = pending_migrations(read_migrations(paths.migrations_dir), applied)
    if pending:
        names = ", ".join(migration.name for migration in pending)
        raise MigrationError(
            f"The database at {paths.database_file} is behind this code. "
            f"Still to apply: {names}. Run `swish db migrate`."
        )


def migrate(paths: Paths) -> list[Migration]:
    """Apply every migration the database hasn't had, each as one transaction. Returns those applied."""
    migrations = read_migrations(paths.migrations_dir)
    with connect(paths) as connection:
        pending = pending_migrations(migrations, applied_migrations(connection))
        for migration in pending:
            try:
                with transaction(connection):
                    connection.execute(migration.sql)
                    connection.execute(
                        queries.RECORD_MIGRATION, [migration.version, migration.name, migration.checksum]
                    )
            except duckdb.Error as error:
                raise MigrationError(
                    f"{migration.name} failed and nothing from it was kept. {error}"
                ) from error
    return pending
