"""The ``swish backtest`` commands. So far one: the naive references scored over a stretch of real
dates, which are the numbers each baseline step has to beat."""

from datetime import date
from typing import Annotated

import typer

from swish.backtest import references
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import Scored, absolute_error, compare_by_date, mean, signed_error
from swish.backtest.walk import AFTERNOON, GAME_TARGETS, PLAYER_TARGETS, RUNS, Walked, walk
from swish.common import Runtime
from swish.db import read_copy

app = typer.Typer(
    help="The backtest: past dates projected one at a time, each from what was known then, and scored.",
    no_args_is_help=True,
)


def _day(text: str, option: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise BacktestError(f'"{text}" isn\'t a date. Write {option} like 2026-11-20.') from None


def _scored(name: str, rows: list[Scored], walked: Walked, target: str, who: str) -> str:
    error, bias = mean(rows, absolute_error), mean(rows, signed_error)
    if error is None or bias is None:
        return f"  {name:<16}nothing projected."
    line = f"  {name:<16}{len(rows):>7,} projected. Mean absolute error {error:.3f}, bias {bias:+.3f}."
    if walked.missing[target]:
        line += f" {walked.missing[target]:,} {who} had no projection."
    return line


@app.command("references")
def references_command(
    context: typer.Context,
    first: Annotated[str, typer.Option("--from", help="The first game date, such as 2026-10-20.")],
    last: Annotated[str, typer.Option("--to", help="The last game date.")],
    run: Annotated[
        str, typer.Option(help="The run whose cutoff is used: morning, afternoon or pre_tip.")
    ] = AFTERNOON,
    holdout: Annotated[
        bool,
        typer.Option(
            "--holdout",
            help="Walk the season held back as well. Only for the one run that confirms a finished stage.",
        ),
    ] = False,
) -> None:
    """Score the naive references over a stretch of past dates.

    Each regular season game from --from to --to is projected from what was known at the run's
    cutoff: every rostered player's minutes and box score counts by his season average and by his
    last five games, and the game's margin and total by the league's average. Each is then set
    against what happened. It reads the working copy of the database, so run `swish db copy` first.
    Nothing is written. Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    if run not in RUNS:
        raise BacktestError(f"There is no {run} run. The runs are {', '.join(RUNS)}.")
    with read_copy(runtime.paths) as db:
        by_season = walk(db, start, end, run, references.season_average, PLAYER_TARGETS, holdout=holdout)
        by_last_five = walk(db, start, end, run, references.last_five, PLAYER_TARGETS, holdout=holdout)
        by_league = walk(db, start, end, run, references.league_average, GAME_TARGETS, holdout=holdout)
    if not by_season.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {by_season.games:,} games on "
        f"{by_season.dates:,} dates."
    )
    for target in PLAYER_TARGETS:
        typer.echo(f"{target.capitalize()}, for each player who played:")
        season, recent = by_season.of(target), by_last_five.of(target)
        typer.echo(_scored("season average", season, by_season, target, "who played"))
        typer.echo(_scored("last five games", recent, by_last_five, target, "who played"))
        compared = compare_by_date(recent, season, absolute_error)
        if compared is not None:
            typer.echo(
                f"  Last five against the season average, on the {compared.rows:,} both projected: "
                f"{compared.difference:+.3f} ({compared.low:+.3f} to {compared.high:+.3f} in 90% of "
                f"resamples of the dates). Better in {compared.wins:.1%} of them."
            )
    for target in GAME_TARGETS:
        typer.echo(f"{target.capitalize()}, for each game:")
        typer.echo(_scored("league average", by_league.of(target), by_league, target, "games"))
    not_played = by_season.not_played[PLAYER_TARGETS[0]]
    typer.echo(
        f"{not_played:,} times the season average projected a rostered player who then didn't play. "
        "Those are left out."
    )
