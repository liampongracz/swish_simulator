"""The ``swish features`` commands: look at the registry, build one game's features by hand, check
real games for leaks, and the daily update, which is the morning chain's.
"""

import time
from collections import Counter
from datetime import date, datetime
from typing import Annotated

import typer

from swish.common import EASTERN, Runtime, SystemClock, report_run
from swish.db import read_copy, refresh_working_copy, visit
from swish.features.builder import build_context
from swish.features.context import Value
from swish.features.errors import FeatureError
from swish.features.leaks import check
from swish.features.registry import read_registry, record_feature_set
from swish.features.update import update

app = typer.Typer(
    help="The feature builder: what the models are given for a game, from what was known at a cutoff.",
    no_args_is_help=True,
)


def new_now() -> datetime:
    """The time written on a new feature set's row. The tests put a fixed time here."""
    return SystemClock().now()


def cutoff_from(text: str) -> datetime:
    """A cutoff as a person types it: a date and a time, in Eastern time unless it carries its own
    zone. 2026-12-05 17:00 and 2026-12-05T22:00:00+00:00 are the same moment."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise FeatureError(
            f'"{text}" isn\'t a time swish can read. Write a cutoff like 2026-12-05 17:00, which is taken '
            "as Eastern time."
        ) from None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=EASTERN)


@app.command("registry")
def registry_command(context: typer.Context) -> None:
    """List the features the registry declares, and the feature set they make.

    It also holds the registry against the code, and says where they differ.
    """
    runtime: Runtime = context.obj
    settings = runtime.settings.features
    registry = read_registry(settings)
    typer.echo(f"Feature set {registry.feature_set_id}: {registry.description}")
    built = {declared.feature_id for declared in registry.features}
    for feature_id, entry in settings.features.items():
        tuning = [f"half-life {entry.half_life_games:g} games"] if entry.half_life_games else []
        tuning += [f"k {entry.k:g}"] if entry.k else []
        tuning += [f"{name} {number:g}" for name, number in sorted(entry.tuned.items())]
        typer.echo(
            f"  {feature_id:<4}{entry.name:<28}stage {entry.stage}  {entry.status:<11}"
            f"version {entry.version}  {entry.window}" + "".join(f", {part}" for part in tuning)
        )
    dropped = len(settings.features) - len(built)
    typer.echo(f"{len(built)} built" + (f", {dropped} dropped." if dropped else "."))


@app.command("build")
def build_command(
    context: typer.Context,
    game_id: Annotated[str, typer.Argument(help="The NBA's ID of the game, such as 0022600315.")],
    at: Annotated[
        str,
        typer.Option(
            "--at", help="The cutoff, such as '2026-12-05 17:00'. Eastern time unless it carries a zone."
        ),
    ],
    stage: Annotated[int, typer.Option(help="The stage to build for: 1, 2 or 3.")] = 1,
    fresh: Annotated[
        bool, typer.Option("--fresh", help="Work the values out again, and replace the saved file.")
    ] = False,
    values: Annotated[
        bool, typer.Option("--values", help="Print every value, and every entry of every table.")
    ] = False,
) -> None:
    """Build one game's features as they stood at a cutoff, and say what was built.

    Only rows known at or before the cutoff are read. The context is saved in the feature cache, and
    read back from there the next time, unless --fresh is given.
    """
    runtime: Runtime = context.obj
    registry = read_registry(runtime.settings.features)
    cutoff = cutoff_from(at)
    with visit(runtime.paths) as db:
        record_feature_set(db, runtime.paths, registry, runtime.checkout.commit, new_now())
        built = build_context(db, runtime.paths, registry, game_id, cutoff, stage=stage, cached=not fresh)
    game = built.game
    typer.echo(
        f"Game {game.game_id} of {game.game_date.isoformat()}, team {game.away_team_id} at team "
        f"{game.home_team_id}, as known at {built.cutoff.astimezone(EASTERN):%Y-%m-%d %H:%M:%S} Eastern."
    )
    typer.echo(f"Feature set {built.feature_set_id}, stage {built.stage}.")
    counts = Counter(value.feature for value in built.values)
    missing = Counter(value.feature for value in built.values if value.number is None and value.text is None)
    tables = Counter(given.feature for given in built.tables)
    for declared in registry.at_stage(built.stage):
        feature_id = declared.feature_id
        gaps = f", {missing[feature_id]} missing" if missing[feature_id] else ""
        fitted = f", {_counted(tables[feature_id], 'table')}" if tables[feature_id] else ""
        typer.echo(
            f"  {feature_id:<4}{declared.settings.name:<28}{counts[feature_id]:,} values{gaps}{fitted}"
        )
    if values:
        for value in built.values:
            typer.echo(f"  {value.feature} {value.name} {_about(value)}: {_shown(value)}")
        for given in built.tables:
            for place, what in given.entries.items():
                typer.echo(f"  {given.feature} {given.name} {place}: {'missing' if what is None else what}")
    typer.echo(f"Context {built.hash}")


@app.command("update")
def update_command(
    context: typer.Context,
    day: Annotated[
        str | None,
        typer.Argument(help="The day whose games are built, such as 2026-12-08. Today, if left out."),
    ] = None,
    at: Annotated[
        str | None,
        typer.Option(
            "--at", help="The cutoff, such as '2026-12-08 06:30', in place of now. Eastern time unless it "
            "carries a zone."
        ),
    ] = None,
    copy: Annotated[
        bool,
        typer.Option(
            "--copy/--no-copy",
            help="Make a fresh working copy of the database first, and build from it. Without, the "
            "database itself is held while the features are built.",
        ),
    ] = True,
    stage: Annotated[
        int, typer.Option(help="The stage to build for: 1, 2 or 3. Its fits are the ones kept for the day.")
    ] = 1,
) -> None:  # fmt: skip
    """The daily update: make a fresh working copy of the database, build the features of the day's
    games from it, and keep the week's fits.

    The working copy is replaced first, as `swish db copy` does. Then each game of the day that
    hasn't tipped has its context built from it, as known now, and saved. The fits those builds ask
    for, which are as of the week's Monday, are worked out afresh and kept on disk, where the day's
    runs read them. It says how long that took. The database itself is held for moments, and not for
    the minute the fits take.

    It is safe to run twice. A day whose games have all tipped, or a day with none, builds nothing
    and still makes the working copy.
    """
    runtime: Runtime = context.obj
    registry = read_registry(runtime.settings.features)
    now = cutoff_from(at) if at is not None else new_now()
    try:
        chosen = date.fromisoformat(day) if day is not None else now.astimezone(EASTERN).date()
    except ValueError:
        raise FeatureError(f'"{day}" isn\'t a day swish can read. Write it like 2026-12-08.') from None
    with visit(runtime.paths) as db:
        record_feature_set(db, runtime.paths, registry, runtime.checkout.commit, new_now())
    copied = ""
    if copy:
        began = time.monotonic()
        file = refresh_working_copy(runtime.paths)
        megabytes, took = file.stat().st_size / 1_000_000, time.monotonic() - began
        typer.echo(f"The working copy is at {file}: {megabytes:.1f} MB, copied in {took:.2f} seconds.")
        copied = f", working copy in {took:.2f} s"
    with (read_copy if copy else visit)(runtime.paths) as db:
        done = update(db, runtime.paths, registry, chosen, now, stage=stage)
    known_at = f"{done.cutoff.astimezone(EASTERN):%Y-%m-%d %H:%M:%S} Eastern"
    values = sum(len(built.values) for built in done.built)
    if not done.built and not done.held:
        typer.echo(f"No game of {chosen.isoformat()} was still to tip at {known_at}, so nothing was built.")
    else:
        typer.echo(
            f"Built the features of {_counted(len(done.built), 'game')} of {chosen.isoformat()}, as known "
            f"at {known_at}, with feature set {registry.feature_set_id}, stage {stage}."
        )
        for built in done.built:
            game = built.game
            typer.echo(
                f"  {game.game_id}  team {game.away_team_id} at team {game.home_team_id}  "
                f"{len(built.values):,} values"
            )
        for game_id, why in done.held:
            typer.echo(f"  {game_id}  not built: {why}")
        typer.echo(
            f"Worked out and kept {_counted(done.fits, 'fit')} as of Monday {done.monday.isoformat()}. "
            f"It took {done.seconds:.1f} seconds."
        )
    if done.weeks_forgotten:
        typer.echo(f"Deleted the fits of {_counted(done.weeks_forgotten, 'earlier week')}.")
    message = f"{_counted(len(done.built), 'game')} built in {done.seconds:.1f} s{copied}"
    if done.held:
        message += f", {_counted(len(done.held), 'game')} not built"
    report_run(rows=values, message=message, partial=bool(done.held))
    if done.held:
        raise typer.Exit(1)


def _about(value: Value) -> str:
    """Whom a value is about: the game, a team, or a player of a team."""
    if value.team_id is None and value.player_id is None:
        return "game"
    about = f"team {value.team_id}" if value.team_id is not None else ""
    about += f" player {value.player_id}" if value.player_id is not None else ""
    return about.strip()


def _shown(value: Value | None) -> str:
    """A value as a person reads it. A value that wasn't given at all is absent."""
    if value is None:
        return "absent"
    shown = value.text if value.text is not None else value.number
    sample = f" (sample {value.sample:g})" if value.sample is not None else ""
    return f"{'missing' if shown is None else shown}{sample}"


@app.command("leaks")
def leaks_command(
    context: typer.Context,
    at: Annotated[
        str,
        typer.Option(
            "--at", help="The cutoff, such as '2026-11-20 17:00'. Eastern time unless it carries a zone."
        ),
    ],
    games: Annotated[
        list[str] | None,
        typer.Argument(help="The games to check. Left out: the games of the cutoff's day still to tip."),
    ] = None,
    stage: Annotated[int, typer.Option(help="The stage to check: 1, 2 or 3.")] = 1,
) -> None:
    """Check on real games that no feature reads the market or past a cutoff.

    Each game's features are worked out three times on a scratch copy of the database: as it came,
    with the odds tables emptied, and with everything learned after the cutoff taken out as well. A
    feature that changes is a leak. Pick a cutoff some weeks back, so there is something later to take
    out. The database itself is only copied, and nothing is saved.
    """
    runtime: Runtime = context.obj
    registry = read_registry(runtime.settings.features)
    found = check(runtime.paths, registry, cutoff_from(at), games or None, stage=stage)
    when = f"{found.cutoff.astimezone(EASTERN):%Y-%m-%d %H:%M:%S} Eastern"
    if not found.games:
        raise FeatureError(
            f"No game of that day was still to tip at {when}. Name a game, or move the cutoff."
        )
    typer.echo(
        f"Leak check as known at {when}: {_counted(len(found.games), 'game')} and "
        f"{_counted(len(found.features), 'feature')} of feature set {registry.feature_set_id}, "
        f"stage {found.stage}."
    )
    typer.echo(
        f"It ran on a scratch copy of the {runtime.environment.value} database, which is deleted. "
        "The database itself wasn't changed."
    )
    typer.echo(f"Emptied the odds tables: {_counted(found.odds_rows, 'row')}.")
    typer.echo(f"Took out what was learned after the cutoff: {_counted(found.rows_forgotten, 'row')}.")
    for table in found.forgotten:
        parts = [f"{table.gone:,} gone"] if table.gone else []
        parts += [f"{table.emptied:,} emptied"] if table.emptied else []
        typer.echo(f"  {table.table:<30}{', '.join(parts) or 'nothing later'}")
    if found.leaks:
        typer.echo(f"{_counted(len(found.leaks), 'value')} changed.")
        for leak in found.leaks:
            value = leak.before or leak.after
            assert value is not None
            typer.echo(
                f"  {leak.feature} {leak.name} {_about(value)}, game {leak.game_id}: "
                f"{_shown(leak.before)} before and {_shown(leak.after)} after. It reads {leak.reads}."
            )
        raise typer.Exit(code=1)
    typer.echo(f"No feature changed: {_counted(found.values, 'value')} came out the same all three times.")
    if not found.rows_forgotten:
        typer.echo(
            "But nothing in the database was learned after this cutoff, so the check couldn't have shown "
            "a feature reading past it. Run it again with an earlier cutoff."
        )


def _counted(number: int, thing: str) -> str:
    return f"{number:,} {thing}" + ("" if number == 1 else "s")
