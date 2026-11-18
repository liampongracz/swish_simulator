"""The ``swish db`` commands."""

import typer

from swish.common import Runtime
from swish.db.connection import connect
from swish.db.migrations import applied_migrations, migrate, pending_migrations, read_migrations
from swish.db.seeds import load_seeds
from swish.db.viewer import VIEWER_URL, open_viewer

app = typer.Typer(
    help="The database: apply migrations, load seed files, show its state and browse it.",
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


@app.command("view")
def view_command(context: typer.Context) -> None:
    """Open a copy of this environment's database in DuckDB's browser UI, to look at and query."""
    runtime: Runtime = context.obj
    with open_viewer(runtime.paths):
        typer.echo(f"Showing a copy of the {runtime.environment.value} database, made just now.")
        typer.echo(f"The viewer is at {VIEWER_URL}. Jobs keep running, and nothing done there is kept.")
        _wait_until_closed()
    typer.echo("Viewer closed and the copy removed.")
