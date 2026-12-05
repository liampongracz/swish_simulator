"""The ``swish backtest`` commands.

``references`` scores the naive references over a stretch of real dates, which gives the numbers each
baseline step has to beat. ``baseline`` scores the baseline over the same kind of stretch and sets it
against them.
"""

from datetime import date
from typing import Annotated

import typer

from swish.backtest import references
from swish.backtest.baseline import baseline
from swish.backtest.errors import BacktestError
from swish.backtest.market import closing_lines, scored_lines
from swish.backtest.scoring import Compared, Scored, absolute_error, compare_by_date, mean, signed_error
from swish.backtest.walk import AFTERNOON, GAME_TARGETS, PLAYER_TARGETS, RUNS, Walked, walk
from swish.common import Runtime
from swish.db import read_copy
from swish.features import read_registry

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


def _compared(new: str, old: str, compared: Compared | None) -> str:
    if compared is None:
        return f"  No game was projected by both {new} and {old}."
    return (
        f"  {new.capitalize()} against {old}, on the {compared.rows:,} both projected: "
        f"{compared.difference:+.3f} ({compared.low:+.3f} to {compared.high:+.3f} in 90% of "
        f"resamples of the dates). Better in {compared.wins:.1%} of them."
    )


def _closing(market: list[Scored]) -> str:
    error, bias = mean(market, absolute_error), mean(market, signed_error)
    if error is None or bias is None:
        return f"  {'closing line':<16}none in the database for these games."
    return (
        f"  {'closing line':<16}{len(market):>7,} with one. Mean absolute error {error:.3f}, "
        f"bias {bias:+.3f}."
    )


def _run(run: str) -> str:
    if run not in RUNS:
        raise BacktestError(f"There is no {run} run. The runs are {', '.join(RUNS)}.")
    return run


_FROM = typer.Option("--from", help="The first game date, such as 2026-10-20.")
_TO = typer.Option("--to", help="The last game date.")
_RUN = typer.Option(help="The run whose cutoff is used: morning, afternoon or pre_tip.")
_HOLDOUT = typer.Option(
    "--holdout",
    help="Walk the season held back as well. Only for the one run that confirms a finished stage.",
)


@app.command("references")
def references_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the naive references over a stretch of past dates.

    Each regular season game from --from to --to is projected from what was known at the run's
    cutoff: every rostered player's minutes and box score counts by his season average and by his
    last five games, and the game's margin and total by the league's average. Each is then set
    against what happened. It reads the working copy of the database, so run `swish db copy` first.
    Nothing is written. Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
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
            typer.echo(_compared("last five", "the season average", compared))
    for target in GAME_TARGETS:
        typer.echo(f"{target.capitalize()}, for each game:")
        typer.echo(_scored("league average", by_league.of(target), by_league, target, "games"))
    not_played = by_season.not_played[PLAYER_TARGETS[0]]
    typer.echo(
        f"{not_played:,} times the season average projected a rostered player who then didn't play. "
        "Those are left out."
    )


@app.command("baseline")
def baseline_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the baseline over a stretch of past dates, against the naive reference and the market.

    Each regular season game from --from to --to is projected from what was known at the run's
    cutoff. So far the baseline gives a game's margin and total, from the team anchors: each team's
    offense, defense and pace, and home court. Each is set against what happened, against the
    league's average on the same games, and against the closing spread and total where the database
    has them. A difference below zero means the baseline's error is the smaller.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        ours = walk(db, start, end, run, baseline(registry), GAME_TARGETS, holdout=holdout)
        league = walk(db, start, end, run, references.league_average, GAME_TARGETS, holdout=holdout)
        lines = closing_lines(db, sorted({row.game_id for row in ours.rows + league.rows}))
    if not ours.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ours.games:,} games on "
        f"{ours.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    for target in GAME_TARGETS:
        mine, average = ours.of(target), league.of(target)
        market = scored_lines(lines, target, mine + average)
        typer.echo(f"{target.capitalize()}, for each game:")
        typer.echo(_scored("baseline", mine, ours, target, "games"))
        typer.echo(_scored("league average", average, league, target, "games"))
        typer.echo(
            _compared("the baseline", "the league average", compare_by_date(mine, average, absolute_error))
        )
        typer.echo(_closing(market))
        if market:
            compared = compare_by_date(mine, market, absolute_error)
            typer.echo(_compared("the baseline", "the closing line", compared))
