"""The ``swish parse`` commands: turn the files in the raw archive into the tables the models read.

Each command reads only the files still on its work list, so it is safe to run twice and picks up
where a stopped run left off. In dev the files are read from the live archive, which is the archive of
record, and the rows go into dev's database.
"""

import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

import typer

from swish.common import Runtime, SystemClock, report_run
from swish.db import visit
from swish.parsers import game_load, names, queries, rebuild, standing, worklist
from swish.parsers.builders import player_names, rosters, snapshot_labels
from swish.parsers.errors import ParserError
from swish.parsers.load_games import GamesReport, Versions, load_games, read_corrections
from swish.parsers.load_injuries import InjuriesReport, load_injury_reports
from swish.parsers.load_lineups import load_lineups
from swish.parsers.load_odds import OddsReport, load_odds
from swish.parsers.load_referees import load_referees
from swish.parsers.load_reference import load_reference
from swish.parsers.load_schedule import load_schedules
from swish.parsers.load_transactions import load_transactions
from swish.parsers.sources import (
    injury_reports,
    lineups,
    odds,
    referees,
    transactions,
)
from swish.parsers.standing import PARSERS

app = typer.Typer(
    help=(
        "The parsers: load the schedule, players, transactions, games, injury reports, referees, lineups "
        "and odds from the raw archive into the database, match the names in them to players, and work "
        "out each team's roster over time."
    ),
    no_args_is_help=True,
)

# How many games a command names one by one before it only counts them.
NAMED = 20


# What `swish parse status` calls a file a parser has to read, and one that was read and is left alone
# until a schedule has been loaded, since it lists a game the last one lacked.
_TO_READ = "to read"
_WAITS = "waiting for the schedule"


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
    from the player index, the draft history, the draft combines, the rosters and the player details.
    Each roster that was fetched live also goes into ref.roster_pulls, with its fetch time."""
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
    if report.roster_pulls:
        typer.echo(
            f"ref.roster_pulls: {_many(report.roster_pull_rows, 'row')} from "
            f"{_many(report.roster_pulls, 'roster')} fetched live."
        )
    for what in report.missing:
        typer.echo(f"The archive has no good copy of {what}, so what it gives is empty.")
    _failures(report.failures)
    report_run(
        rows=report.players_changed + report.season_rows + report.roster_pull_rows,
        message=f"{_many(report.files_parsed, 'file')} read",
        partial=bool(report.failures or report.missing),
    )
    if report.failures:
        raise typer.Exit(1)


def _games(games: dict[str, str] | list[str], one: str, more: str | None = None, held: bool = False) -> None:
    """Say how many games something is true of, and name the first of them with the reason. ``one`` is
    the wording for a single game and ``more`` for several, where the two differ. ``held`` says the
    games are held, so `swish parse held` lists the ones not named here."""
    if not games:
        return
    typer.echo(f"{_many(len(games), 'game')} {one if len(games) == 1 else more or one}:")
    reasons = games if isinstance(games, dict) else dict.fromkeys(games, "")
    for game_id, why in list(reasons.items())[:NAMED]:
        typer.echo(f"  {game_id}{': ' + why if why else ''}")
    if len(games) > NAMED:
        rest = " `swish parse held` lists every game that is held." if held else ""
        typer.echo(f"  and {len(games) - NAMED:,} more.{rest}")


def _games_report(report: GamesReport) -> None:
    if report.attempted:
        typer.echo(
            f"Loaded {_many(report.loaded, 'game')}, {report.with_spells:,} with every player's spells "
            "on the floor."
        )
    for table, count in sorted(report.rows.items()):
        typer.echo(f"  {table}: {_many(count, 'row')}")
    if report.loaded:
        typer.echo(f"  ref.officials: {_many(report.officials, 'official')}")
    _games(
        report.failed,
        "couldn't be loaded and keeps what it had",
        "couldn't be loaded and keep what they had",
    )
    _games(
        report.broke,
        "met an error the parser didn't expect, keeps what it had and is tried again by the next run",
        "met an error the parser didn't expect, keep what they had and are tried again by the next run",
    )
    _games(report.without_spells, "was loaded without spells", "were loaded without spells")
    if report.kept_spells:
        typer.echo(
            f"The spells of {_many(report.kept_spells, 'held game')} stay as the last full load left them, "
            "with the events built on them."
        )
    if report.loaded:
        typer.echo(
            f"The play-by-play's running score follows its actions in {_many(report.with_events, 'game')}. "
            f"{_many(report.fixes, 'later fix', 'later fixes')} from the NBA's second play-by-play "
            f"{'was' if report.fixes == 1 else 'were'} put on the actions."
        )
    _games(
        report.without_events,
        "has no play-by-play that can be used",
        "have no play-by-play that can be used",
    )
    if report.loaded:
        from_feed = report.spells_from_play_by_play
        typer.echo(
            f"{_many(report.full, 'game')} passed the box score test and "
            f"{'has its' if report.full == 1 else 'have their'} events, possessions, chances and stints "
            "loaded."
            + (
                f" In {_many(from_feed, 'game')} with no usable rotation the spells were worked out from "
                "the play-by-play."
                if from_feed
                else ""
            )
        )
    if report.corrected:
        lines = sum(report.corrected.values())
        typer.echo(
            f"{_many(lines, 'line')} of the corrections file {'was' if lines == 1 else 'were'} used, on "
            f"{_many(len(report.corrected), 'game')}."
        )
    for step in game_load.STEPS:
        _games(
            report.held.get(step, {}),
            f"is held at the step {step} and keeps the events it had",
            f"are held at the step {step} and keep the events they had",
            held=True,
        )
    for name, games in sorted(report.checks.items()):
        _games(games, f"didn't pass the check {name}, which is written in ops.game_loads")
    for action, count in sorted(report.unknown_actions.items()):
        typer.echo(
            f"An action the parser doesn't know, kept as it arrived in {_many(count, 'game')}: {action}"
        )
    for status, count in sorted(report.unknown_statuses.items()):
        typer.echo(
            f"A player status the parser doesn't know, kept as it arrived in {_many(count, 'game')}: {status}"
        )
    waiting = len(report.not_scheduled)
    if waiting:
        typer.echo(
            f"{_many(waiting, 'game')} with files in the archive "
            f"{'is' if waiting == 1 else 'are'}n't in core.games, and "
            f"{'was' if waiting == 1 else 'were'} left for the next run. Run `swish parse schedule` first."
        )
    if report.left:
        typer.echo(f"{_many(report.left, 'game')} still to load. Run the command again for the rest.")


@app.command("games")
def games_command(
    context: typer.Context,
    limit: Annotated[
        int | None, typer.Option(min=1, help="Load at most this many games, oldest first.")
    ] = None,
    game: Annotated[
        list[str] | None,
        typer.Option(
            "--game",
            help="Load this game and no other, even if nothing of it has changed. It can be given more "
            "than once.",
        ),
    ] = None,
) -> None:
    """Load each finished game's box scores, spells on the floor and events: the player and team
    lines, the tracking, hustle and matchup statistics, the officials, and who was on the floor when.
    The play-by-play is read and built into possessions, chances and stints, which are loaded with the
    game's actions when the game passes the box score test.

    A game is loaded whole from the newest copy of each of its files, and a game that was loaded
    before is replaced. Run `swish parse schedule` first, since a game needs its row in core.games.
    """
    runtime: Runtime = context.obj
    parsers = runtime.settings.parsers.versions
    versions = Versions(box_scores=parsers.box_scores, rotation=parsers.rotation, events=parsers.events)
    report = load_games(runtime.paths, versions, new_now(), limit, only=game or ())
    if not report.attempted and not report.not_scheduled:
        typer.echo("No game is waiting to be loaded.")
        return
    _games_report(report)
    _failures(report.failures)
    report_run(
        rows=sum(report.rows.values()),
        message=f"{_many(report.loaded, 'game')} loaded",
        partial=bool(report.failed or report.broke or report.failures or report.not_scheduled or report.left),
    )
    if report.failed or report.broke or report.failures:
        raise typer.Exit(1)


def _injuries_report(report: InjuriesReport) -> None:
    typer.echo(
        f"Loaded {_many(report.loaded, 'report')}: {_many(report.rows, 'row')}, {report.not_submitted:,} "
        "of them for a team that hadn't filed."
    )
    if report.older_copies:
        typer.echo(f"  Skipped {_many(report.older_copies, 'older copy', 'older copies')} of a report.")
    if report.rows_joined:
        typer.echo(f"  {_many(report.rows_joined, 'row')} cut in two by a page break, put back together.")
    if report.left_out:
        typer.echo(
            f"  Left out {_many(sum(report.left_out.values()), 'row')} of "
            f"{_many(len(report.left_out), 'game')} that aren't on the schedule, over every report that "
            "lists them:"
        )
        for game, count in sorted(report.left_out.items())[:NAMED]:
            typer.echo(f"    {game}: {_many(count, 'row')}")
        if len(report.left_out) > NAMED:
            typer.echo(f"    and {len(report.left_out) - NAMED:,} more")
    if report.waiting:
        typer.echo(
            f"  {_many(len(report.waiting), 'report lists', 'reports list')} a game that may still be put "
            "on the schedule. Its other rows are loaded, and it is read again once `swish parse schedule` "
            "has loaded a newer one."
        )
    if report.uncategorized:
        typer.echo(
            f"  {_many(sum(report.uncategorized.values()), 'row has', 'rows have')} a reason that no "
            "keyword fits, so no category. Add a line to database/seeds/ref.reason_keywords.csv:"
        )
        for reason, count in report.uncategorized.most_common(NAMED):
            typer.echo(f"    {reason}: {_many(count, 'row')}")
        if len(report.uncategorized) > NAMED:
            typer.echo(f"    and {len(report.uncategorized) - NAMED:,} more")


@app.command("injuries")
def injuries_command(
    context: typer.Context,
    limit: Annotated[
        int | None, typer.Option(min=1, help="Read at most this many reports, oldest first.")
    ] = None,
) -> None:
    """Load each injury report into pregame.injury_reports: one row per player per report, with his
    status and the reason as printed, and one row for each team that hadn't filed yet.

    A report is loaded whole or not at all. Rows of a game that isn't on the schedule are left out
    and counted. Run `swish parse schedule` first, since a row needs its game in core.games. Then
    each name printed for the games of those rows is matched to a player, as `swish parse names` does
    for every game.
    """
    runtime: Runtime = context.obj
    parsers = runtime.settings.parsers
    report = load_injury_reports(
        runtime.paths, parsers.versions.injury_reports, new_now(), limit, parsers.injury_reports.workers
    )
    if not report.files:
        typer.echo("No injury report is waiting to be read.")
        return
    _injuries_report(report)
    _match_players(runtime, player_names.INJURIES, report.games)
    typer.echo(
        f"Reading took {report.read_seconds / report.files:.2f} seconds a report, "
        f"{report.slowest_seconds:.2f} for the slowest. The run took {report.seconds:,.0f} seconds."
    )
    if report.left:
        typer.echo(f"{_many(report.left, 'report')} still to read.")
    _failures(report.failures)
    report_run(
        rows=report.rows,
        message=f"{_many(report.loaded, 'report')} loaded",
        partial=bool(report.failures or report.waiting or report.uncategorized or report.left),
    )
    if report.failures:
        raise typer.Exit(1)


@app.command("referees")
def referees_command(context: typer.Context) -> None:
    """Load each saved version of the NBA's referee assignments page into
    pregame.referee_assignments: one row per official per game per version, with his role. Then match
    the officials to ref.officials, and give every game no saved page lists its crew from the box
    score.

    Run `swish parse schedule` first, and `swish parse games` for the crews of past games.
    """
    runtime: Runtime = context.obj
    report = load_referees(runtime.paths, runtime.settings.parsers.versions.referees, new_now())
    built = report.built
    assert built is not None
    if report.pages or report.failures:
        typer.echo(
            f"Read {_many(report.pages, 'version')} of the referee page, {report.with_crews:,} with "
            f"crews: {_many(report.rows, 'row')}."
        )
    else:
        typer.echo("No version of the referee page is waiting to be read.")
    if report.left_out:
        verb = "isn't" if len(report.left_out) == 1 else "aren't"
        typer.echo(
            f"  {_many(len(report.left_out), 'game')} a page lists {verb} on the schedule, so left out:"
        )
        for game, count in sorted(report.left_out.items())[:NAMED]:
            typer.echo(f"    {game}, on {_many(count, 'version')}")
    if report.waiting:
        typer.echo(
            f"  {_many(len(report.waiting), 'version lists', 'versions list')} a game that may still be "
            "put on the schedule. Its other rows are loaded, and it is read again once `swish parse "
            "schedule` has loaded a newer one."
        )
    if built.matched:
        typer.echo(f"Matched {_many(built.matched, 'official')} a page had named before his first game.")
    if built.unmatched:
        typer.echo(
            f"{_many(len(built.unmatched), 'official has', 'officials have')} no match in ref.officials "
            f"yet, and are kept by name: {', '.join(built.unmatched[:NAMED])}."
        )
    typer.echo(
        "Crews from the box score, for the games no saved page lists: "
        f"{_many(built.backfilled_games, 'game')}, {_many(built.backfilled_rows, 'row')}."
    )
    _failures(report.failures)
    report_run(
        rows=report.rows,
        message=f"{_many(report.pages, 'version')} of the referee page loaded",
        partial=bool(report.failures or report.waiting or report.left_out),
    )
    if report.failures:
        raise typer.Exit(1)


@app.command("lineups")
def lineups_command(context: typer.Context) -> None:
    """Load what the NBA's daily lineups file said of each team into pregame.lineups: the expected
    five, the active list and the confirmed five, each from the time the first saved copy shows it.
    Then write the actual lineup of each loaded game, from its box score, and a confirmed lineup from
    the box score for each team whose own the file doesn't have from before the tip, dated 20 minutes
    before it.

    Run `swish parse schedule` first, and `swish parse games` for the actual lineups.
    """
    runtime: Runtime = context.obj
    report = load_lineups(runtime.paths, runtime.settings.parsers.versions.lineups, new_now())
    built, recovered = report.built, report.recovered
    assert built is not None and recovered is not None
    if report.days or report.failures:
        kinds = ", ".join(
            f"{report.versions[kind]:,} {kind}" for kind in lineups.LINEUP_TYPES if report.versions[kind]
        )
        typer.echo(
            f"Read {_many(report.copies, 'copy', 'copies')} of the lineups file, for "
            f"{_many(report.days, 'day')}: {_many(sum(report.versions.values()), 'version')} of a "
            f"team's entry{f' ({kinds})' if kinds else ''}, {_many(report.rows, 'row')}."
        )
    else:
        typer.echo("No copy of the lineups file is waiting to be read.")
    if report.left_out:
        verb = "isn't" if len(report.left_out) == 1 else "aren't"
        typer.echo(
            f"  {_many(len(report.left_out), 'game')} the file lists {verb} on the schedule, so left out:"
        )
        for game, count in sorted(report.left_out.items())[:NAMED]:
            typer.echo(f"    {game}, in {_many(count, 'copy', 'copies')}")
    if report.waiting:
        typer.echo(
            f"  {_many(report.waiting, 'copy lists', 'copies list')} a game that may still be put on the "
            "schedule. The other games are loaded, and the day is read again once `swish parse schedule` "
            "has loaded a newer one."
        )
    typer.echo(
        f"Actual lineups from the box score: {_many(built.games, 'game')}, {_many(built.rows, 'row')}."
    )
    typer.echo(
        "Confirmed lineups recovered from the box score, for a team whose own wasn't caught before the "
        f"tip: {_many(recovered.teams, 'team')}, {_many(recovered.rows, 'row')}."
    )
    _failures(report.failures)
    report_run(
        rows=report.rows + built.rows + recovered.rows,
        message=f"{_many(report.copies, 'copy', 'copies')} of the lineups file loaded",
        partial=bool(report.failures or report.waiting or report.left_out),
    )
    if report.failures:
        raise typer.Exit(1)


def _left_out_prices(what: str, counts: Counter[str], add: str) -> None:
    if not counts:
        return
    typer.echo(f"  {_many(sum(counts.values()), 'price')} left out for {what}. {add}")
    for name, count in counts.most_common(NAMED):
        typer.echo(f"    {name}: {_many(count, 'price')}")
    if len(counts) > NAMED:
        typer.echo(f"    and {len(counts) - NAMED:,} more")


def _odds_report(report: OddsReport) -> None:
    typer.echo(
        f"Read {_many(report.files, 'odds response')}: {_many(report.snapshots, 'snapshot')} of a game, "
        f"{_many(report.prices, 'price')}."
    )
    if report.in_play:
        typer.echo(
            f"  {_many(report.in_play, 'listing')} of a game that had started, so with in-play prices, "
            "not read."
        )
    if report.no_prices:
        typer.echo(f"  {_many(report.no_prices, 'listing')} of a game with no prices.")
    if report.listed_twice:
        typer.echo(
            f"  {_many(report.listed_twice, 'price')} a book listed twice. The better one for the bettor "
            "is kept."
        )
    if report.left_out:
        verb = "isn't" if len(report.left_out) == 1 else "aren't"
        typer.echo(
            f"  {_many(len(report.left_out), 'game')} the responses list {verb} on the schedule, so left out:"
        )
        for game, count in sorted(report.left_out.items())[:NAMED]:
            typer.echo(f"    {game}, in {_many(count, 'response')}")
        if len(report.left_out) > NAMED:
            typer.echo(f"    and {len(report.left_out) - NAMED:,} more")
    if report.waiting:
        typer.echo(
            f"  {_many(report.waiting, 'response lists', 'responses list')} a game that may still be put "
            "on the schedule. The other games are loaded, and the response is read again once `swish "
            "parse schedule` has loaded a newer one."
        )
    _left_out_prices(
        "a book that isn't in the seed file",
        report.unknown_books,
        "Add it to database/seeds/market.books.csv:",
    )
    _left_out_prices(
        "a market that isn't in the seed file",
        report.unknown_markets,
        "Add it to database/seeds/market.markets.csv:",
    )
    _left_out_prices(
        "an outcome its market can't have", report.unknown_outcomes, "By market and the name given:"
    )


@app.command("odds")
def odds_command(
    context: typer.Context,
    limit: Annotated[
        int | None, typer.Option(min=1, help="Read at most this many responses, oldest first.")
    ] = None,
) -> None:
    """Load the prices in each saved response from The Odds API into market.odds_snapshots and
    market.odds: one snapshot for each game a response has pre-game prices for, and one row for each
    price. Then remove the snapshots taken after a game's real tip, label the rest morning, afternoon,
    pre_tip, closing or interval, and match each name in the props of the games loaded to a player, as
    `swish parse names` does for every game.

    Run `swish parse schedule` first, since a snapshot needs its game in core.games. The real tips come
    from `swish parse games`.
    """
    _load_the_odds(context, limit)


def _load_the_odds(context: typer.Context, limit: int | None, labels_at: datetime | None = None) -> None:
    """What `swish parse odds` does. ``labels_at`` is the time a game counts as started or not for its
    closing label, which is now unless the full rebuild gives the time it began."""
    runtime: Runtime = context.obj
    parsers = runtime.settings.parsers
    report = load_odds(
        runtime.paths,
        parsers.versions.odds,
        runtime.settings.collectors.odds,
        new_now(),
        limit,
        parsers.odds.workers,
        labels_at,
    )
    built = report.built
    assert built is not None
    if report.files or report.failures:
        _odds_report(report)
    else:
        typer.echo("No odds response is waiting to be read.")
    if built.in_play:
        typer.echo(f"Removed {_many(built.in_play, 'snapshot')} taken at or after the real tip of its game.")
    typer.echo(f"Labels set or changed on {_many(built.relabeled, 'snapshot')}.")
    _match_players(runtime, player_names.ODDS, report.prop_games)
    if report.files:
        typer.echo(f"The run took {report.seconds:,.0f} seconds.")
    if report.left:
        typer.echo(f"{_many(report.left, 'response')} still to read.")
    _failures(report.failures)
    unknown = report.unknown_books or report.unknown_markets or report.unknown_outcomes
    report_run(
        rows=report.snapshots + report.prices,
        message=f"{_many(report.files, 'odds response')} loaded",
        partial=bool(report.failures or report.waiting or report.left_out or unknown or report.left),
    )
    if report.failures:
        raise typer.Exit(1)


# What each source's rows are called, for the lines about names.
NAMED_IN = {player_names.INJURIES: "The injury reports", player_names.ODDS: "The prop odds"}
MATCHED_BY = (
    (names.EXACT, "by the name itself"),
    (names.MANUAL, "by a line of the seed file"),
    (names.SHORTENED, "by a first name cut short"),
    (names.SHARED, "to more than one player, each on his team"),
)


def _season(season: int) -> str:
    return f"{season}-{(season + 1) % 100:02d}"


def _match_players(runtime: Runtime, source: str, games: Collection[str]) -> None:
    """Match the names printed for the games a parser has just loaded rows of, and say so in one line.
    Nothing is done or said when it loaded no name, as with a response of game lines."""
    if not games:
        return
    built = player_names.build(runtime.paths, [source], games)
    if built.no_players:
        typer.echo(
            "No name was matched to a player, since ref.players is empty. Run `swish parse reference`, "
            "then `swish parse names`."
        )
        return
    found = built.sources[source]
    waiting = (
        f" {_many(len(found.waiting), 'name waits', 'names wait')} for review: run `swish parse names` "
        "to see them."
        if found.waiting
        else ""
    )
    typer.echo(
        f"Players: {_many(found.rows_changed, 'row')} given a player, "
        f"{found.names - len(found.waiting):,} of {_many(found.names, 'name')} matched.{waiting}"
    )


def _waiting_line(waiting: player_names.Waiting) -> str:
    seasons = _season(waiting.first_season)
    if waiting.last_season != waiting.first_season:
        seasons += f" to {_season(waiting.last_season)}"
    if waiting.fits:
        why = f"{len(waiting.fits)} players fit: {' and '.join(waiting.fits)}."
    elif waiting.suggested is not None:
        why = f"Nearest: {waiting.suggested_name} ({waiting.suggested})."
    else:
        why = (
            "Nobody near it is on the team."
            if waiting.source == player_names.INJURIES
            else ("Nobody near it is in the game.")
        )
    return f'  {waiting.source}: "{waiting.name}", {_many(waiting.rows, "row")}, {seasons}. {why}'


@app.command("names")
def names_command(context: typer.Context) -> None:
    """Match every name on the injury reports and in the prop odds to a player again, and show the
    names that wait for review.

    A name is matched to the one player it fits on the team, or in the game, it is printed for. Each
    row of pregame.injury_reports and market.odds gets its player, and ref.id_map gets a row for each
    name. Run it after `swish parse reference` and `swish parse games`, and after a change to
    database/seeds/ref.player_names.csv. The injury report and odds parsers do the same for the games
    they load rows of.

    The names are read from a copy of the database, and the database itself is held only while the rows
    that differ are written.
    """
    runtime: Runtime = context.obj
    built = player_names.build(runtime.paths)
    if built.no_players:
        typer.echo("ref.players is empty, so no name can be matched. Run `swish parse reference` first.")
        raise typer.Exit(1)
    waiting = []
    for source, found in built.sources.items():
        if not found.names:
            typer.echo(f"{NAMED_IN[source]}: no names.")
            continue
        matched = [f"{found.matched[method]:,} {how}" for method, how in MATCHED_BY if found.matched[method]]
        typer.echo(
            f"{NAMED_IN[source]}: {_many(found.names, 'name')} on {_many(found.rows, 'row')}. "
            f"Matched: {', '.join(matched) or 'none'}. Waiting for review: {len(found.waiting):,}."
        )
        typer.echo(
            f"  {_many(found.rows_changed, 'row')} given a player or another one. "
            f"{_many(found.rows_without, 'row has', 'rows have')} a name and no player."
        )
        waiting += found.waiting
    if waiting:
        typer.echo("Waiting for review:")
        for each in waiting[:NAMED]:
            typer.echo(_waiting_line(each))
        if len(waiting) > NAMED:
            typer.echo(f"  and {len(waiting) - NAMED:,} more, in ref.id_map")
        typer.echo(
            "To match a name, add a line with it and the player's ID to database/seeds/ref.player_names.csv, "
            "then run `swish db seed` and `swish parse names`."
        )
    if built.nameless:
        who = ", ".join(str(player_id) for player_id in built.nameless[:NAMED])
        typer.echo(
            f"{_many(len(built.nameless), 'player')} listed for a game with no name in ref.players or in the "
            f"seed file, so nothing printed can be matched: {who}."
        )
    report_run(
        rows=sum(found.rows_changed for found in built.sources.values()),
        message=f"{_many(sum(found.names for found in built.sources.values()), 'name')} looked at",
    )


# The parsers the react lane runs, each with the kinds of file it reads: the pre-game files, and the
# transaction log, whose afternoon copy must reach the afternoon run.
PREGAME = {
    "transactions": (transactions.PARSER, transactions.FILES),
    "injuries": (injury_reports.PARSER, injury_reports.FILES),
    "referees": (referees.PARSER, referees.FILES),
    "lineups": (lineups.PARSER, lineups.FILES),
    "odds": (odds.PARSER, odds.FILES),
}


# The react lane's parsers that bring a new record of who is on a team, after which the rosters are
# worked out again.
ROSTER_RECORDS_FROM = {"transactions", "injuries"}


@dataclass(frozen=True)
class _Step:
    """One parser's command as a run of several left it."""

    name: str
    seconds: float
    # False when it ended saying that a file or a game couldn't be read.
    ok: bool


def _counted(counts: Counter[str]) -> str:
    return ", ".join(f"{name} ({count:,})" for name, count in counts.most_common(NAMED))


@app.command("transactions")
def transactions_command(context: typer.Context) -> None:
    """Load the NBA's transaction log into ref.transactions: one row per player per signing, waiver,
    trade, waiver claim and change of contract, with the time the move could first be known.

    That time is when the first saved copy that shows the move was fetched, or 6:00 AM Eastern on the
    day after the move if that is earlier. Then run `swish parse rosters`, which reads the table.
    """
    runtime: Runtime = context.obj
    report = load_transactions(runtime.paths, runtime.settings.parsers.versions.transactions, new_now())
    if not report.files and not report.failures:
        typer.echo("No copy of the transaction log is waiting to be read.")
        return
    if report.kept:
        typer.echo(
            "ref.transactions stays as it was. The run had to start again from the first copy, and a copy it "
            "needs can't be read now. The next run tries again."
        )
        _failures(report.failures)
        report_run(message="a copy of the log read before can't be read now", partial=True)
        raise typer.Exit(1)
    start = ", starting again from the first" if report.from_the_start else ""
    typer.echo(f"Read {_many(report.files, 'copy', 'copies')} of the log{start}.")
    typer.echo(
        f"ref.transactions: {_many(report.moves, 'move')}, {report.added:,} added and {report.changed:,} "
        f"changed. {report.added_live:,} of those added are known from the pull that showed them, and "
        "the rest from the morning after their date."
    )
    if report.withdrawn:
        typer.echo(
            f"  {_many(report.withdrawn, 'move is', 'moves are')} no longer in the log, and marked withdrawn."
        )
    typer.echo(
        f"  The newest copy has {_many(report.without_player, 'row')} for picks and cash, which name no "
        "player and are left out."
    )
    if report.unknown_kinds:
        typer.echo(
            f"  {_many(sum(report.unknown_kinds.values()), 'move is', 'moves are')} of a kind the parser "
            f"doesn't know, and the rosters builder passes over them: {_counted(report.unknown_kinds)}. "
            "Add the kind to swish/parsers/sources/transactions.py."
        )
    if report.unknown_contracts:
        typer.echo(
            f"  {_many(sum(report.unknown_contracts.values()), 'signing names', 'signings name')} a "
            f"contract the parser doesn't know, so they have none: {_counted(report.unknown_contracts)}. "
            "Add the wording to swish/parsers/sources/transactions.py."
        )
    _failures(report.failures)
    report_run(
        rows=report.added + report.changed,
        message=f"{_many(report.files, 'copy', 'copies')} of the log read",
        partial=bool(report.failures or report.unknown_kinds or report.unknown_contracts),
    )
    if report.failures:
        raise typer.Exit(1)


# How the builder's report names each record that shows a spell's start or end.
ROSTER_RECORDS = (
    (rosters.LOG, "the transaction log"),
    (rosters.BOX_SCORE, "a box score list"),
    (rosters.ROSTER_PULL, "a roster pull"),
    (rosters.INJURY_REPORT, "an injury report"),
    (rosters.TEN_DAY_RULE, "a 10-day contract running out"),
    (rosters.OFFSEASON_RULE, "the offseason rule"),
)


def _by_record(counts: Counter[str]) -> str:
    return ", ".join(f"{counts[record]:,} by {name}" for record, name in ROSTER_RECORDS if counts[record])


def _why(lacked: rosters.Lacked) -> str:
    """Why a morning roster lacked a player, in words."""
    if lacked.why == rosters.JOINED_THAT_DAY:
        return "joined that day, by the log"
    if lacked.why == rosters.LOGGED_LATER:
        return "joined by a move the log dates after the game"
    if lacked.why == rosters.TAKEN_OFF:
        return f"taken off by {dict(ROSTER_RECORDS)[lacked.taken_off_by or '']}"
    return "in no record before that day"


@app.command("rosters")
def rosters_command(
    context: typer.Context,
    misses: Annotated[
        int | None,
        typer.Option(
            "--misses",
            help="List each time the morning roster lacked a player who then played 10 minutes or more, "
            "for the season that starts in this year.",
        ),
    ] = None,
) -> None:
    """Work out ref.rosters again: each player's spells on each team, with the time each arrival and
    each leaving could first be known.

    It reads the transaction log, the box score lists, the live roster pulls and the injury reports
    from the tables, so run it after the parsers that load them. Then it sets each team's list in each
    regular season game against the roster known at 10:00 AM Eastern that morning, by season, and says
    why the roster lacked each player who went on to play 10 minutes or more.
    """
    runtime: Runtime = context.obj
    built = rosters.build(runtime.paths, new_now())
    typer.echo(
        f"Read {_many(built.moves, 'move')} of the transaction log, "
        f"{_many(built.box_score_lists, 'box score list')}, {_many(built.roster_pulls, 'roster pull')} and "
        f"{_many(built.report_names, 'name')} from the injury reports."
    )
    typer.echo(
        f"ref.rosters: {_many(built.spells, 'spell')}, {built.current:,} of them current. "
        f"{built.written:,} written and {built.removed:,} removed."
    )
    if built.spells:
        typer.echo(f"  Started: {_by_record(built.started_by)}.")
        if built.ended_by:
            typer.echo(f"  Ended: {_by_record(built.ended_by)}.")
        typer.echo(
            f"  Contracts: {built.by_contract[transactions.STANDARD]:,} standard, "
            f"{built.by_contract[transactions.TWO_WAY]:,} two-way, "
            f"{built.by_contract[transactions.TEN_DAY]:,} 10-day and {built.by_contract[None]:,} that no "
            "record names."
        )
    if built.check:
        typer.echo(
            f"Each team's list in each regular season game, against the roster known at "
            f"{rosters.MORNING_RUN_HOUR}:00 AM Eastern that day:"
        )
    for check in built.check:
        games = check.team_games
        typer.echo(
            f"  {_season(check.season)} {games:>5,} team-games. The roster lacked a listed player in "
            f"{check.lacking:,} ({check.lacking / games:.1%}), one who played 10 minutes or more in "
            f"{check.lacking_a_regular:,} ({check.lacking_a_regular / games:.1%}), and had a player the "
            f"list lacked in {check.with_extra:,} ({check.with_extra / games:.1%})."
        )
    if built.lacked:
        typer.echo("Why the roster lacked a player who then played 10 minutes or more, each time it did:")
    for season in sorted({lacked.season for lacked in built.lacked}):
        reasons = Counter(_why(lacked) for lacked in built.lacked if lacked.season == season)
        typer.echo(
            f"  {_season(season)} {reasons.total():>5,} times: "
            + ", ".join(f"{count:,} {reason}" for reason, count in reasons.most_common())
            + "."
        )
    if misses is not None:
        typer.echo(f"Each time in {_season(misses)}:")
        for lacked in built.lacked:
            if lacked.season == misses:
                since = f" on {lacked.taken_off_on.isoformat()}" if lacked.taken_off_on else ""
                typer.echo(
                    f"  {lacked.game_date.isoformat()} {lacked.team or lacked.team_id} "
                    f"{lacked.player or 'no name'} ({lacked.player_id}): {_why(lacked)}{since}."
                )
    report_run(rows=built.written + built.removed, message=f"{_many(built.spells, 'spell')} worked out")


def stopwatch() -> float:
    """Seconds on a clock that only runs forward. The tests put a fixed one here."""
    return time.perf_counter()


def _steps(
    context: typer.Context, limit: int | None = None, labels_at: datetime | None = None
) -> dict[str, Callable[[], None]]:
    """Every parser's command, in the order a full load runs them: the schedule, the players and the
    transaction log, then the games, then the pre-game files, which need the games' teams and tips,
    then the names, then the rosters, which need all of them. ``limit`` caps the two parsers that read
    many small files. ``labels_at`` is the time the odds are labeled as of, when it isn't now."""
    return {
        "schedule": lambda: schedule_command(context),
        "reference": lambda: reference_command(context),
        "transactions": lambda: transactions_command(context),
        "games": lambda: games_command(context, limit=None),
        "injuries": lambda: injuries_command(context, limit=limit),
        "referees": lambda: referees_command(context),
        "lineups": lambda: lineups_command(context),
        "odds": lambda: _load_the_odds(context, limit, labels_at),
        "names": lambda: names_command(context),
        "rosters": lambda: rosters_command(context),
    }


def _run(steps: Iterable[tuple[str, Callable[[], None]]]) -> list[_Step]:
    """Run each command in turn. One that ends saying it couldn't read a file, or couldn't start,
    doesn't stop the rest."""
    done = []
    for name, command in steps:
        typer.echo(f"swish parse {name}:")
        started = stopwatch()
        ok = True
        try:
            command()
        except typer.Exit as stop:
            ok = stop.exit_code == 0
        except ParserError as error:
            # A parser that can't start, say with no schedule loaded yet, says why and the rest go on.
            typer.echo(str(error))
            ok = False
        done.append(_Step(name, stopwatch() - started, ok))
    return done


def _took(seconds: float) -> str:
    """A length of time in words, to the second."""
    minutes, left = divmod(round(seconds), 60)
    if not minutes:
        return _many(left, "second")
    return f"{_many(minutes, 'minute')} {_many(left, 'second')}"


def _timing(done: list[_Step]) -> str:
    """Say how long the run took and how long each parser took of it. Returns the total in words."""
    total = _took(sum(step.seconds for step in done))
    each = ", ".join(f"{step.name} {_took(step.seconds)}" for step in done)
    typer.echo(f"The run took {total}: {each}.")
    return total


def _note_failures(runtime: Runtime) -> None:
    """Keep the files that couldn't be read lately where the scheduler's watch job looks for them."""
    now = new_now()
    with visit(runtime.paths) as db:
        failed = standing.failed_lately(db, now)
    standing.keep_failures(runtime.paths, failed, now)


def _ended_badly(done: list[_Step]) -> str:
    """The parsers that ended badly, by name. Empty when none did."""
    return ", ".join(step.name for step in done if not step.ok)


def _end(done: list[_Step]) -> None:
    bad = _ended_badly(done)
    if bad:
        typer.echo(f"Ended badly: {bad}. Each says why above.")
        raise typer.Exit(1)


@app.command("daily")
def daily_command(context: typer.Context) -> None:
    """Run every parser over the files it still has to read, in order: the schedule, the players, the
    transaction log, the games, the injury reports, the referee page, the lineups file, the odds, and
    then the names and the rosters.

    The morning chain runs it after the collectors' daily run. It is also how to catch up after days
    away, and how a first load is done: every parser picks up where it left off.
    """
    done = _run(_steps(context).items())
    _note_failures(context.obj)
    total = _timing(done)
    bad = _ended_badly(done)
    report_run(message=f"ended badly: {bad}" if bad else f"every parser run, in {total}")
    _end(done)


@app.command("pregame")
def pregame_command(
    context: typer.Context,
    limit: Annotated[
        int | None,
        typer.Option(min=1, help="Read at most this many injury reports and odds responses, oldest first."),
    ] = None,
) -> None:
    """Read the pre-game files that are waiting: the transaction log, injury reports, the referee page,
    the lineups file and the odds. A parser with nothing waiting isn't run. After the log or an injury
    report, the rosters are worked out again.

    The react lane runs it every minute, so a file is in the tables within a minute or two of its pull.
    """
    runtime: Runtime = context.obj
    versions = runtime.settings.parsers.versions
    now = new_now()
    with visit(runtime.paths) as db:
        [(scheduled,)] = db.execute(queries.ANY_GAME).fetchall()
        failed = standing.failed_lately(db, now)
        waiting = {
            name: worklist.due(db, files, parser, getattr(versions, parser), now)
            for name, (parser, files) in PREGAME.items()
        }
    if not any(waiting.values()) or not scheduled:
        # Written every minute, so a file that failed stops being told of a day after it was fetched.
        standing.keep_failures(runtime.paths, failed, new_now())
    if not any(waiting.values()):
        typer.echo("No pre-game file is waiting to be read.")
        return
    if not scheduled:
        # Before the first load every minute would otherwise end badly, and set off an alert.
        typer.echo(
            f"{_many(sum(waiting.values()), 'pre-game file waits', 'pre-game files wait')} to be read, and "
            "the schedule isn't loaded yet. `swish parse daily` loads everything, in order."
        )
        return
    steps = _steps(context, limit)
    ran = [name for name, count in waiting.items() if count]
    if ROSTER_RECORDS_FROM & set(ran):
        ran.append("rosters")
    done = _run((name, steps[name]) for name in ran)
    _note_failures(runtime)
    _end(done)


@app.command("rebuild")
def rebuild_command(
    context: typer.Context,
    yes: Annotated[bool, typer.Option("--yes", help="Go ahead without asking.")] = False,
) -> None:
    """Empty every table the parsers fill and load it again from the archive, then say how long it
    took and whether every table came back with the same rows.

    The tables are those of the ref, core, pregame and market schemas, but for the seeded ones. Nothing
    in the archive, the seed files or the other schemas is changed. Run `swish parse daily` first, so
    that the tables being compared have every file in them. In live, pause the lanes first.

    An odds snapshot is a game's close only once the game has started, so its label depends on the
    time of day. The rebuild labels the odds as of the time it began, both in the tables as they
    stand and when it loads them again, so that a game that started since the last run, or starts
    during this one, doesn't make a table differ.
    """
    runtime: Runtime = context.obj
    paths = runtime.paths
    versions = runtime.settings.parsers.versions
    began = new_now()
    with visit(paths) as db:
        waiting = sum(
            worklist.due(db, [kind], parser, getattr(versions, parser), began)
            for kind, parser in PARSERS.items()
        )
    before = rebuild.states(paths)
    rows = sum(state.rows for state in before.values())
    if not yes:
        typer.confirm(
            f"This deletes {_many(rows, 'row')} from the {len(before)} tables the parsers fill in the "
            f"{paths.environment.value} database, and loads them again from the archive. Go on?",
            abort=True,
        )
    labeled = snapshot_labels.build(paths, runtime.settings.collectors.odds, (), began)
    if labeled.in_play:
        typer.echo(
            f"Removed {_many(labeled.in_play, 'snapshot')} taken at or after the real tip of its game."
        )
    if labeled.relabeled:
        typer.echo(
            f"Labels brought up to now on {_many(labeled.relabeled, 'snapshot')} first, as the next run "
            "would have."
        )
    if labeled.in_play or labeled.relabeled:
        before = rebuild.states(paths)
        rows = sum(state.rows for state in before.values())
    emptied = rebuild.empty(paths)
    typer.echo(
        f"Emptied {_many(emptied.tables, 'table')} of {_many(emptied.rows, 'row')}, and put "
        f"{_many(emptied.files, 'file')} back on the work lists."
    )
    done = _run(_steps(context, labels_at=began).items())
    _note_failures(runtime)
    after = rebuild.states(paths)
    total = _timing(done)
    typer.echo(f"The tables hold {_many(sum(state.rows for state in after.values()), 'row')}.")
    differ = rebuild.differences(before, after) if rows else []
    if not rows:
        typer.echo("The tables were empty before, so there is nothing to compare the rebuild with.")
    elif not differ:
        typer.echo("Every table came back with the same rows as before.")
    else:
        typer.echo(f"{_many(len(differ), 'table')} didn't come back as before:")
        for line in differ:
            typer.echo(f"  {line}")
        if waiting:
            typer.echo(
                f"{_many(waiting, 'file was', 'files were')} still waiting to be read before the rebuild, "
                "so a table can differ for that reason alone."
            )
    report_run(message=f"rebuilt in {total}", partial=bool(differ))
    if differ:
        raise typer.Exit(1)
    _end(done)


@app.command("held")
def held_command(context: typer.Context) -> None:
    """Show the held list: every game whose last load stopped at a step, with the step and the reason.
    Nothing is changed.

    A held game keeps its box scores, and the events of its last good load if it had one. A game held
    after the events can be let through by a line in database/corrections.toml, which corrects an action
    or accepts one named difference. `swish parse games` then loads the game again.
    """
    runtime: Runtime = context.obj
    lines = read_corrections(runtime.paths)
    with visit(runtime.paths) as db:
        held = db.execute(queries.HELD_GAMES).fetchall()
        [(never_tried,)] = db.execute(queries.NEVER_TRIED).fetchall()
    if not held:
        typer.echo("No game is held.")
    else:
        typer.echo(f"{_many(len(held), 'game is', 'games are')} held:")
    for game_id, game_date, away, home, load_status, step, message in held:
        kept = ", keeps the events of an earlier load" if load_status == game_load.FULL else ""
        typer.echo(f"  {game_id}  {game_date}  {away} at {home}  held at {step}{kept}: {message}")
    if never_tried:
        typer.echo(
            f"{_many(never_tried, 'final game has', 'final games have')} not been tried yet. `swish parse "
            "games` tries a game once its box score is in the archive."
        )
    typer.echo(
        f"The corrections file has {_many(len(lines), 'line')} for {_many(len(lines.by_game), 'game')}."
    )


@app.command("status")
def status_command(context: typer.Context) -> None:
    """Show how far the parsers have got: the files each one has read or still has to read, and what
    the tables hold. Nothing is changed."""
    runtime: Runtime = context.obj
    versions, now = runtime.settings.parsers.versions, new_now()
    with visit(runtime.paths) as db:
        files = db.execute(queries.FILE_STANDING, [worklist.waits_since(now), now]).fetchall()
        games = db.execute(queries.GAME_COUNTS).fetchall()
        [(players, with_birth_date, with_wingspan)] = db.execute(queries.PLAYER_COUNTS).fetchall()
        [(seasons, season_rows)] = db.execute(queries.PLAYER_SEASON_COUNTS).fetchall()
        loads = db.execute(queries.LOAD_COUNTS).fetchall()
        failed = db.execute(queries.FAILED_LOADS).fetchall()
        held = len(db.execute(queries.HELD_GAMES).fetchall())
        [(official_count,)] = db.execute(queries.OFFICIAL_COUNT).fetchall()
        [(moves, withdrawn)] = db.execute(queries.TRANSACTION_COUNTS).fetchall()
        [(spells, current_spells)] = db.execute(queries.ROSTER_COUNTS).fetchall()
        injuries = db.execute(queries.INJURY_REPORT_COUNTS).fetchall()
        [(from_page, from_box, no_official)] = db.execute(queries.REFEREE_COUNTS).fetchall()
        [(expected, confirmed, recovered, actual, lineup_rows)] = db.execute(
            queries.LINEUP_COUNTS, [lineups.SOURCE]
        ).fetchall()
        odds_counts = db.execute(queries.ODDS_COUNTS).fetchall()
        name_counts = db.execute(queries.ID_MAP_COUNTS).fetchall()

    counts: dict[str, Counter[str]] = {name: Counter() for name in dict.fromkeys(PARSERS.values())}
    no_parser = 0
    for source, endpoint, status, parser, version, waits, count, _ in files:
        name = PARSERS.get((source, endpoint))
        if name is None:
            no_parser += count if status == worklist.PENDING else 0
            continue
        if worklist.is_due(status, waits, parser, version, name, getattr(versions, name)):
            status = _TO_READ
        elif waits:
            status = _WAITS
        counts[name][status] += count
    typer.echo("Files:")
    width = max(len(name) for name in counts) + 1
    for name, found in counts.items():
        listed = ", ".join(
            f"{found[word]:,} {word}"
            for word in (_TO_READ, _WAITS, worklist.PARSED, worklist.SKIPPED, worklist.FAILED)
            if found[word]
        )
        typer.echo(f"  {name:<{width}} {listed or 'none in the archive'}")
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
    typer.echo(f"ref.officials: {_many(official_count, 'official')}.")
    typer.echo(f"ref.transactions: {_many(moves, 'move')}, {withdrawn:,} of them withdrawn.")
    typer.echo(f"ref.rosters: {_many(spells, 'spell')}, {current_spells:,} of them current.")
    typer.echo("Games loaded, of those that are final, leaving the preseason out:")
    if not any(loaded or final for _, loaded, _, final, _ in loads):
        typer.echo("  none")
    for season, loaded, with_spells, final, full in loads:
        if loaded or final:
            typer.echo(
                f"  {season}-{(season + 1) % 100:02d} {loaded:>5,} of {final:,} with box scores, "
                f"{with_spells:,} with spells, {full:,} with events"
            )
    typer.echo("pregame.injury_reports, by the season of the game:")
    if not injuries:
        typer.echo("  empty")
    for season, reports, row_count, not_submitted, no_category in injuries:
        without = f", {no_category:,} with a reason in no category" if no_category else ""
        typer.echo(
            f"  {season}-{(season + 1) % 100:02d} {_many(reports, 'report')}, {_many(row_count, 'row')}, "
            f"{not_submitted:,} for a team that hadn't filed{without}"
        )
    typer.echo(
        f"pregame.referee_assignments: {_many(from_page, 'game')} from the referee page and {from_box:,} "
        f"from the box score, {_many(no_official, 'official')} with no match."
    )
    typer.echo(
        f"pregame.lineups: {_many(expected, 'game')} with an expected lineup, {confirmed:,} with a "
        f"confirmed one, {recovered:,} with one recovered from the box score and {actual:,} with the "
        f"actual one, {_many(lineup_rows, 'row')}."
    )
    typer.echo("market.odds_snapshots, by the season of the game:")
    if not odds_counts:
        typer.echo("  empty")
    for season, market_set, snapshots, prices, with_odds, with_close, late in odds_counts:
        late_closes = f", {late:,} of them late" if late else ""
        typer.echo(
            f"  {season}-{(season + 1) % 100:02d} {market_set:<10} {_many(snapshots, 'snapshot')} of "
            f"{_many(with_odds, 'game')}, {_many(prices, 'price')}, {with_close:,} with a closing "
            f"snapshot{late_closes}"
        )
    typer.echo("ref.id_map, the names matched to players:")
    if not name_counts:
        typer.echo("  empty")
    for source, matched, shared, waiting in name_counts:
        typer.echo(
            f"  {source:<10} {_many(matched + shared, 'name')} matched, {waiting:,} waiting for review"
        )
    if held:
        typer.echo(
            f"{_many(held, 'game is', 'games are')} held. `swish parse held` lists each with its reason."
        )
    if failed:
        typer.echo(f"{_many(len(failed), 'game')} couldn't be loaded on the last try:")
        for game_id, step, message in failed:
            typer.echo(f"  {game_id}, held at {step}: {message}")
