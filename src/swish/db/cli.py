"""The ``swish db`` commands."""

import typer

from swish.common import Runtime
from swish.db.connection import connect
from swish.db.migrations import applied_migrations, migrate, pending_migrations, read_migrations
from swish.db.seeds import load_seeds

app = typer.Typer(
    help="The database: apply migrations, load seed files and show its state.", no_args_is_help=True
)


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
