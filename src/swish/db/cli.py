"""The ``swish db`` commands."""

import time
from datetime import UTC, datetime

import typer

from swish.common import EASTERN, Runtime, report_run
from swish.db.connection import connect
from swish.db.copies import refresh_working_copy
from swish.db.exports import export_schemas
from swish.db.migrations import applied_migrations, migrate, pending_migrations, read_migrations
from swish.db.seeds import load_seeds
from swish.db.viewer import VIEWER_URL, open_viewer

app = typer.Typer(
    help="The database: apply migrations, load seed files, show its state, copy it, export it and browse it.",
    no_args_is_help=True,
)


def _wait_until_closed() -> None:
    """Keep the viewer open until the person presses Enter or Ctrl-C."""
    try:
        input("Press Enter here to close the viewer. ")
    except (EOFError, KeyboardInterrupt):
        typer.echo("")


@app.command("migrate")
def migrate_command(context: typer.Context) -> None:
    """Apply the migrations in database/migrations that this environment's database hasn't had."""
    runtime: Runtime = context.obj
    applied = migrate(runtime.paths)
    for migration in applied:
        typer.echo(f"applied  {migration.name}")
    total = len(read_migrations(runtime.paths.migrations_dir))
    if not applied:
        typer.echo(f"Nothing to apply. The {runtime.environment.value} database is at migration {total:04d}.")
    else:
        typer.echo(f"The {runtime.environment.value} database is now at migration {total:04d}.")


@app.command("seed")
def seed_command(context: typer.Context) -> None:
    """Replace the rows of each lookup table with the rows of its file in database/seeds."""
    runtime: Runtime = context.obj
    seeds = load_seeds(runtime.paths)
    for seed in seeds:
        typer.echo(f"loaded  {seed.table_name}  {len(seed.rows)} rows")
    if not seeds:
        typer.echo("There are no seed files yet.")


@app.command("status")
def status_command(context: typer.Context) -> None:
    """Show where this environment's database is and which migrations it has had."""
    runtime: Runtime = context.obj
    paths = runtime.paths
    typer.echo(f"environment  {runtime.environment.value}")
    typer.echo(f"database     {paths.database_file}")
    copy = paths.database_working_file
    if copy.is_file():
        made = datetime.fromtimestamp(copy.stat().st_mtime, UTC)
        typer.echo(f"working copy {copy}  made {made:%Y-%m-%d %H:%M} UTC")
    else:
        typer.echo("working copy none yet. Run `swish db copy`.")
    migrations = read_migrations(paths.migrations_dir)
    if not paths.database_file.is_file():
        typer.echo(f"migrations   none applied, {len(migrations)} to apply. Run `swish db migrate`.")
        return
    with connect(paths) as connection:
        applied = applied_migrations(connection)
    pending = pending_migrations(migrations, applied)
    for row in applied:
        typer.echo(f"applied      {row.name}  {row.applied_at:%Y-%m-%d %H:%M} UTC")
    for migration in pending:
        typer.echo(f"to apply     {migration.name}")
    if pending:
        typer.echo("Run `swish db migrate`.")


@app.command("copy")
def copy_command(context: typer.Context) -> None:
    """Replace the working copy with a copy of this environment's database as it is now.

    Backtests, model fits, the UI's history pages and notebooks read the working copy, so that none of
    them holds the database while a job needs it. The morning chain makes a fresh one each day, and a
    deploy makes one after it migrates.
    """
    runtime: Runtime = context.obj
    began = time.monotonic()
    file = refresh_working_copy(runtime.paths)
    megabytes = file.stat().st_size / 1_000_000
    took = time.monotonic() - began
    typer.echo(f"The working copy is at {file}: {megabytes:.1f} MB, copied in {took:.2f} seconds.")
    report_run(message=f"{megabytes:.1f} MB copied in {took:.2f} s")


@app.command("export")
def export_command(context: typer.Context) -> None:
    """Write the tables that can't be rebuilt from the archive to Parquet files under `exports`.

    These are the ops, model and output schemas. The Monday chain does this each week and copies the
    files to the backup, which is `swish backup weekly`.
    """
    runtime: Runtime = context.obj
    now = datetime.now(UTC)
    folder = runtime.paths.exports / now.astimezone(EASTERN).date().isoformat()
    made = export_schemas(runtime.paths, folder, now, runtime.checkout.commit)
    for table in made.exported:
        typer.echo(f"{table.name:<28}{table.rows:>10,} rows")
    typer.echo(f"Exported {len(made.exported)} tables to {made.folder}.")


@app.command("view")
def view_command(context: typer.Context) -> None:
    """Open a copy of this environment's database in DuckDB's browser UI, to look at and query."""
    runtime: Runtime = context.obj
    with open_viewer(runtime.paths):
        typer.echo(f"Showing a copy of the {runtime.environment.value} database, made just now.")
        typer.echo(f"The viewer is at {VIEWER_URL}. Jobs keep running, and nothing done there is kept.")
        _wait_until_closed()
    typer.echo("Viewer closed and the copy removed.")
