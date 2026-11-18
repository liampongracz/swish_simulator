"""The ``swish collect`` commands: fetch from the outside sources into the raw archive.

Each command can be typed by a person, and cron uses the same ones. Every one is safe to run twice,
picks up where a stopped run left off, and has a ``--dry-run`` that prints the plan and fetches nothing.
"""

from collections import Counter
from datetime import date, datetime
from typing import Annotated

import typer

from swish.archive import Archive, load_pending
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Fetcher, Outcome, Result, Retry, Transport, WebTransport
from swish.common import Clock, Paths, Runtime, SwishError, SystemClock

# The modules in ``sources`` bring in nba_api, which takes a moment to load. The commands below import
# them when they run, so every other swish command starts as fast as before.

app = typer.Typer(
    help="The collectors: fetch schedules, game files and the rest into the raw archive.",
    no_args_is_help=True,
)

# How long a request itself takes, for the estimate a plan prints.
_ANSWER_SECONDS = 0.5

_WORDS = {
    Result.SAVED: "saved",
    Result.REJECTED: "turned down",
    Result.FAILED: "failed",
    Result.STOPPED: "not tried",
}


def new_transport() -> Transport:
    """The transport a command sends its requests with. The tests put saved responses here."""
    return WebTransport()


def new_clock() -> Clock:
    return SystemClock()


def _fetcher(runtime: Runtime) -> Fetcher:
    clock = new_clock()
    archive = Archive(runtime.paths, clock, written_by=runtime.checkout.commit)
    return Fetcher(runtime.paths, runtime.settings, archive, new_transport(), clock)


def _load_manifest(paths: Paths) -> None:
    """Add the manifest rows for what was just saved. The files are safe whether or not this works."""
    try:
        load_pending(paths)
    except SwishError as error:
        typer.echo(
            "The files are saved, and their rows in the database's list of files are still to add: "
            f"{error} Then run `swish archive sync`."
        )


def _local(when: datetime) -> str:
    """A time on this computer's clock, such as Nov 18, 6:01 PM."""
    return f"{when.astimezone():%b %-d, %-I:%M %p}"


def _many(count: int, one: str, more: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else more or one + 's'}"


def _minutes(seconds: float) -> str:
    if seconds < 90:
        return f"about {max(round(seconds), 1)} seconds"
    return f"about {_many(round(seconds / 60), 'minute')}"


def _stop_notes(stopped: dict[str, datetime]) -> list[str]:
    return [
        f"{name} failed several requests in a row, so swish is leaving it alone until {_local(until)}. "
        "Run the same command again after that."
        for name, until in sorted(stopped.items())
    ]


def _retry_note(retry: Retry) -> None:
    typer.echo(f"  {retry.problem}. Trying again at {retry.at.astimezone():%-I:%M:%S %p}.")


@app.command("schedule")
def schedule_command(
    context: typer.Context,
    season: Annotated[
        str | None,
        typer.Option(help="A past season, such as 2025-26. Without it, the current season is fetched."),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Say what would be fetched. Fetch nothing.")
    ] = False,
) -> None:
    """Fetch a season's schedule: every game, its tip time and whether it is finished.

    The schedule is saved only when it has changed. The other collectors read the newest saved copy.
    """
    from swish.collectors.sources import schedule

    runtime: Runtime = context.obj
    paths = runtime.paths
    job = schedule.job(paths, season)
    what = f"the {season} schedule" if season else "the current season's schedule"

    if dry_run:
        typer.echo(f"Would fetch {what} from {job.request.host}: 1 request.")
        saved = schedule.saved_seasons(paths)
        for each in saved:
            loaded = schedule.load(paths, each)
            if loaded is not None and loaded.fetched_at is not None:
                typer.echo(
                    f"  saved now: {each}, fetched {_local(loaded.fetched_at)}, {len(loaded.games):,} games"
                )
        if not saved:
            typer.echo("  No schedule is saved yet.")
        typer.echo("Dry run: nothing was fetched.")
        return

    fetcher = _fetcher(runtime)
    (outcome,) = fetcher.run([job], on_retry=_retry_note)
    if outcome.result in (Result.SAVED, Result.REJECTED):
        _load_manifest(paths)
    companion = outcome.companion
    if outcome.done and companion is not None and companion.season is not None:
        loaded = schedule.load(paths, companion.season)
        assert loaded is not None
        finished = sum(game.finished for game in loaded.games)
        if outcome.result is Result.SAVED:
            typer.echo(f"Saved the {loaded.season} schedule to {paths.archive / companion.path}")
        else:
            typer.echo(
                f"The {loaded.season} schedule is the same as the copy saved {_local(companion.fetched_at)}, "
                "so nothing new was saved."
            )
        typer.echo(
            f"  {loaded.listed:,} games listed. swish collects {len(loaded.games):,} of them "
            f"(no preseason or All-Star games), and {finished:,} are finished."
        )
        return
    if outcome.result is Result.REJECTED and companion is not None:
        typer.echo(f"The schedule that came back was turned down: {outcome.detail}.", err=True)
        typer.echo(f"  It is kept for a look at {paths.archive / companion.path}", err=True)
    elif outcome.result is Result.FAILED:
        typer.echo(f"The schedule could not be fetched: {outcome.detail}.", err=True)
    for note in _stop_notes(fetcher.stopped()):
        typer.echo(note, err=True)
    raise typer.Exit(1)


def _day(value: str, option: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise CollectorError(f'{option} "{value}" is not a date. Write it like 2026-11-09.') from None


@app.command("games")
def games_command(
    context: typer.Context,
    first: Annotated[str, typer.Option("--from", help="The first game date, such as 2026-11-09.")],
    last: Annotated[
        str | None, typer.Option("--to", help="The last game date. Without it, only the first date.")
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print the plan. Fetch nothing.")] = False,
) -> None:
    """Fetch the eight files of every finished game in a range of dates.

    Dates are game dates in Eastern time. A file the archive already holds is not fetched again, so the
    command can be stopped and run again. Run `swish collect schedule` first: the games come from the
    newest saved schedule.
    """
    from swish.collectors.sources import games

    runtime: Runtime = context.obj
    paths = runtime.paths
    start = _day(first, "--from")
    end = _day(last, "--to") if last is not None else start
    if end < start:
        raise CollectorError(f"--to {end} is before --from {start}.")

    plan = games.plan(paths, start, end)
    if not plan.schedules:
        raise CollectorError("No schedule is saved yet. Run `swish collect schedule` first.")
    for each in plan.schedules:
        if each.fetched_at is not None:
            typer.echo(f"Schedule: {each.season}, fetched {_local(each.fetched_at)}.")
    span = f"{start}" if start == end else f"{start} to {end}"
    if not plan.games and not plan.not_finished:
        typer.echo(
            f"The saved schedules list no games for {span}. For a past season, run "
            "`swish collect schedule --season 2025-26` with that season first."
        )
        return

    jobs = plan.jobs
    typer.echo(
        f"{span}: {_many(len(plan.games), 'finished game')}, {_many(len(jobs) + plan.held, 'file')}. "
        f"{plan.held:,} already saved, {len(jobs):,} to fetch."
    )
    by_host = Counter(job.request.host for job in jobs)
    if jobs:
        seconds = 0.0
        for name, count in by_host.items():
            rule = runtime.settings.collectors.hosts[name]
            seconds += count * ((rule.min_gap_seconds + rule.max_gap_seconds) / 2 + _ANSWER_SECONDS)
        hosts = ", ".join(f"{count:,} from {name}" for name, count in sorted(by_host.items()))
        typer.echo(f"  {hosts}. That takes {_minutes(seconds)}.")
    if plan.not_finished:
        typer.echo(
            f"  {_many(len(plan.not_finished), 'game')} in these dates "
            f"{'is' if len(plan.not_finished) == 1 else 'are'}n't finished in the saved schedule and "
            f"{'is' if len(plan.not_finished) == 1 else 'are'} left out. "
            "Run `swish collect schedule` for a newer one."
        )

    if dry_run:
        to_fetch: Counter[date] = Counter()
        on_day: Counter[date] = Counter()
        for game in plan.games:
            on_day[game.game.day] += 1
            to_fetch[game.game.day] += len(game.jobs)
        for day in sorted(on_day):
            typer.echo(
                f"  {day}  {_many(on_day[day], 'game'):>8}  {_many(to_fetch[day], 'file'):>9} to fetch"
            )
        typer.echo("Dry run: nothing was fetched.")
        return
    if not jobs:
        typer.echo("Nothing to fetch.")
        return

    names = {(file.source, file.endpoint): file.name for file in games.FILES}
    waiting = {game.game.game_id: len(game.jobs) for game in plan.games if game.jobs}
    ended: dict[str, list[Outcome]] = {game_id: [] for game_id in waiting}
    by_id = {game.game.game_id: game.game for game in plan.games}
    total = len(waiting)
    shown = 0

    def report(outcome: Outcome) -> None:
        nonlocal shown
        game_id = outcome.job.pull.game_id
        assert game_id is not None
        ended[game_id].append(outcome)
        if len(ended[game_id]) < waiting[game_id]:
            return
        shown += 1
        game = by_id[game_id]
        counts = Counter(outcome.result for outcome in ended[game_id])
        parts = [f"{counts[result]} {word}" for result, word in _WORDS.items() if counts[result]]
        typer.echo(
            f"[{shown:>{len(str(total))}}/{total}] {game.day} {game.away:>3} at {game.home:<3}  "
            f"{', '.join(parts)}"
        )
        for each in ended[game_id]:
            if each.result in (Result.REJECTED, Result.FAILED):
                pull = each.job.pull
                typer.echo(f"      {names[pull.source, pull.endpoint]}: {each.detail}")

    fetcher = _fetcher(runtime)
    try:
        outcomes = fetcher.run(jobs, report, on_retry=_retry_note)
    finally:
        # Also after Ctrl-C, so that what a stopped run saved is listed.
        _load_manifest(paths)

    counts = Counter(outcome.result for outcome in outcomes)
    typer.echo(
        f"{_many(len(outcomes), 'file')}: "
        + ", ".join(f"{counts[result]:,} {word}" for result, word in _WORDS.items())
        + "."
    )
    if counts[Result.REJECTED]:
        typer.echo(
            f"A file that was turned down is kept under {paths.archive_rejected} for a look, and is "
            "fetched again by the next run."
        )
    for note in _stop_notes(fetcher.stopped()):
        typer.echo(note, err=True)
    if len(outcomes) > counts[Result.SAVED]:
        if not fetcher.stopped():
            typer.echo("Run the same command again to fetch what is missing.")
        raise typer.Exit(1 if counts[Result.FAILED] or counts[Result.STOPPED] else 0)
