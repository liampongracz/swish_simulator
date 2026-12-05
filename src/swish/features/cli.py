"""The ``swish features`` commands: look at the registry, and build one game's features by hand.

The daily update and the builds a run asks for come with step FB5. These two are for a person.
"""

from collections import Counter
from datetime import datetime
from typing import Annotated

import typer

from swish.common import EASTERN, Runtime, SystemClock
from swish.db import visit
from swish.features.builder import build_context
from swish.features.errors import FeatureError
from swish.features.registry import read_registry, record_feature_set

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
    values: Annotated[bool, typer.Option("--values", help="Print every value.")] = False,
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
    for declared in registry.at_stage(built.stage):
        feature_id = declared.feature_id
        gaps = f", {missing[feature_id]} missing" if missing[feature_id] else ""
        typer.echo(f"  {feature_id:<4}{declared.settings.name:<28}{counts[feature_id]:,} values{gaps}")
    if values:
        for value in built.values:
            about = "game" if value.team_id is None and value.player_id is None else ""
            about += f"team {value.team_id}" if value.team_id is not None else ""
            about += f" player {value.player_id}" if value.player_id is not None else ""
            shown = value.text if value.text is not None else value.number
            sample = f" (sample {value.sample:g})" if value.sample is not None else ""
            typer.echo(
                f"  {value.feature} {value.name} {about.strip()}: "
                f"{'missing' if shown is None else shown}{sample}"
            )
    typer.echo(f"Context {built.hash}")
