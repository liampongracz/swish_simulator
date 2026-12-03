"""The ``swish parse`` commands: turn the files in the raw archive into the tables the models read.

Each command reads only the files still on its work list, so it is safe to run twice and picks up
where a stopped run left off. In dev the files are read from the live archive, which is the archive of
record, and the rows go into dev's database.
"""

from collections import Counter
from datetime import datetime

import typer

from swish.common import Runtime, SystemClock, report_run
from swish.db import visit
from swish.parsers import queries, worklist
from swish.parsers.load_reference import load_reference
from swish.parsers.load_schedule import load_schedules
from swish.parsers.sources import reference, schedule

app = typer.Typer(
    help="The parsers: load the schedule, players and games from the raw archive into the database.",
    no_args_is_help=True,
)

# Every kind of file a parser reads so far, with the parser's name.
PARSERS = {
    **dict.fromkeys(schedule.FILES, schedule.PARSER),
    **dict.fromkeys(reference.FILES, reference.PARSER),
}


def new_now() -> datetime:
    """The time written on the rows a command loads. The tests put a fixed time here."""
    return SystemClock().now()


def _many(count: int, one: str, more: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else more or one + 's'}"


def _failures(failures: list[str]) -> None:
    if not failures:
        return
    typer.echo(f"{_many(len(failures), 'file')} couldn't be read:")
    for line in failures:
        typer.echo(f"  {line}")


@app.command("schedule")
def schedule_command(context: typer.Context) -> None:
    """Load each season's newest schedule into core.games, with a row for each team in each game, then
    work out rest days, travel and time zone change.

    Run `swish db seed` first: the teams, their names and the arenas come from the seed files.
    """
    runtime: Runtime = context.obj
    report = load_schedules(runtime.paths, runtime.settings.parsers.versions.schedule, new_now())
    if not report.loads and not report.failures:
        typer.echo("No schedule file is waiting to be read.")
        return
    for load in report.loads:
        typer.echo(f"{load.season}: {_many(load.games, 'game')} from file {load.file_id}.")
        for why, count in sorted(load.left_out.items()):
            typer.echo(f"  Left out, {why}: {count:,}.")
        if load.removed:
            typer.echo(f"  Removed {_many(load.removed, 'game')} the schedule no longer lists.")
        if load.gone_but_loaded:
            typer.echo(
                f"  {_many(len(load.gone_but_loaded), 'game')} the schedule no longer lists already "
                f"have rows loaded, and were left as they are: {', '.join(load.gone_but_loaded)}."
            )
        if load.unmatched_preseason_games:
            typer.echo(
                f"  {_many(load.unmatched_preseason_games, 'preseason game')} at a site that isn't in "
                "ref.venues, which is left empty for them."
            )
        for arena, count in sorted(load.unmatched_arenas.items()):
            typer.echo(
                f"  No arena matched for {_many(count, 'game')} at {arena}. Add it to "
                "database/seeds/ref.venue_names.csv, and to ref.venues.csv if the building is new."
            )
        for line in load.unknown:
            typer.echo(f"  {line}")
    if report.superseded:
        typer.echo(f"Skipped {_many(report.superseded, 'older schedule file')}.")
    if report.loads:
        typer.echo(f"Schedule context: {_many(report.context_rows, 'row')} changed.")
    _failures(report.failures)
    unmatched = sum(sum(load.unmatched_arenas.values()) for load in report.loads)
    unknown = sum(len(load.unknown) for load in report.loads)
    report_run(
        rows=sum(load.games for load in report.loads),
        message=f"{_many(len(report.loads), 'season')} loaded",
        partial=bool(report.failures or unmatched or unknown),
    )
    if report.failures:
        raise typer.Exit(1)


@app.command("reference")
def reference_command(context: typer.Context) -> None:
    """Load the players into ref.players, and each completed season's totals into ref.player_seasons,
    from the player index, the draft history, the draft combines, the rosters and the player details."""
    runtime: Runtime = context.obj
    report = load_reference(runtime.paths, runtime.settings.parsers.versions.reference, new_now())
    read = report.files_parsed + report.files_skipped
    if not read and not report.failures:
        typer.echo("No reference file is waiting to be read.")
        return
    typer.echo(
        f"Read {_many(report.files_parsed, 'file')} and skipped {report.files_skipped:,} that a newer "
        "file replaces or that are of a season still being played."
    )
    typer.echo(
        f"ref.players: {_many(report.players, 'player')}, {report.players_changed:,} added or changed. "
        f"{report.with_birth_date:,} have a birth date."
    )
    if report.seasons_loaded:
        first, last = report.seasons_loaded[0], report.seasons_loaded[-1]
        span = f"{first}" if first == last else f"{first} to {last}"
        typer.echo(
            f"ref.player_seasons: {_many(report.season_rows, 'row')} for "
            f"{_many(len(report.seasons_loaded), 'season')} starting in {span}."
        )
    for what in report.missing:
        typer.echo(f"The archive has no good copy of {what}, so what it gives is empty.")
    _failures(report.failures)
    report_run(
        rows=report.players_changed + report.season_rows,
        message=f"{_many(report.files_parsed, 'file')} read",
        partial=bool(report.failures or report.missing),
    )
    if report.failures:
        raise typer.Exit(1)


@app.command("status")
def status_command(context: typer.Context) -> None:
    """Show how far the parsers have got: the files each one has read or still has to read, and what
    the tables hold. Nothing is changed."""
    runtime: Runtime = context.obj
    versions = runtime.settings.parsers.versions
    with visit(runtime.paths) as db:
        files = db.execute(queries.FILE_COUNTS).fetchall()
        games = db.execute(queries.GAME_COUNTS).fetchall()
        [(players, with_birth_date, with_wingspan)] = db.execute(queries.PLAYER_COUNTS).fetchall()
        [(seasons, season_rows)] = db.execute(queries.PLAYER_SEASON_COUNTS).fetchall()

    counts: dict[str, Counter[str]] = {name: Counter() for name in dict.fromkeys(PARSERS.values())}
    no_parser = 0
    for source, endpoint, status, parser, version, count in files:
        name = PARSERS.get((source, endpoint))
        if name is None:
            no_parser += count if status == worklist.PENDING else 0
            continue
        behind = parser == name and (version or 0) < getattr(versions, name)
        counts[name]["to read" if status == worklist.PENDING or behind else status] += count
    typer.echo("Files:")
    for name, found in counts.items():
        listed = ", ".join(
            f"{found[word]:,} {word}"
            for word in ("to read", worklist.PARSED, worklist.SKIPPED, worklist.FAILED)
            if found[word]
        )
        typer.echo(f"  {name:<10} {listed or 'none in the archive'}")
    typer.echo(f"  {_many(no_parser, 'waiting file')} of kinds no parser reads yet.")

    typer.echo("core.games:")
    if not games:
        typer.echo("  empty")
    for season, season_type, count, final, no_venue in games:
        without = f", {no_venue:,} with no arena matched" if no_venue else ""
        name = f"{season}-{(season + 1) % 100:02d} {season_type:<10}"
        typer.echo(f"  {name} {count:>5,} {'game' if count == 1 else 'games'}, {final:,} final{without}")
    typer.echo(
        f"ref.players: {_many(players, 'player')}, {with_birth_date:,} with a birth date and "
        f"{with_wingspan:,} with a wingspan."
    )
    typer.echo(f"ref.player_seasons: {_many(season_rows, 'row')} for {_many(seasons, 'season')}.")
