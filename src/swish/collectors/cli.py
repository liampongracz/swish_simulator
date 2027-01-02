"""The ``swish collect`` commands: fetch from the outside sources into the raw archive.

Each command can be typed by a person, and cron uses the same ones. Every one is safe to run twice,
picks up where a stopped run left off, and has a ``--dry-run`` that prints the plan and fetches nothing.
"""

import os
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

import typer

from swish.archive import Archive, PendingError, load_pending
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Fetcher, Job, Outcome, Result, Retry, Transport, WebTransport
from swish.collectors.long_runs import DeployWaitingError, ends_for_a_deploy
from swish.collectors.plans import PlannedPull
from swish.common import (
    EASTERN,
    Clock,
    Environment,
    OddsSettings,
    Paths,
    Runtime,
    Settings,
    SwishError,
    SystemClock,
    report_run,
)

if TYPE_CHECKING:
    from swish.collectors.planner import Standing
    from swish.collectors.sources.games import GamePlan
    from swish.collectors.sources.odds import Credits
    from swish.collectors.timed import TimedReport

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


def keep_awake() -> "subprocess.Popen[bytes] | None":
    """Ask macOS not to fall asleep while this program runs. It still sleeps when the lid is shut.

    Does nothing on a computer without the caffeinate tool.
    """
    tool = shutil.which("caffeinate")
    if tool is None:
        return None
    return subprocess.Popen([tool, "-i", "-s", "-w", str(os.getpid())])


_AWAKE_LINE = "The Mac is kept awake while this runs, as long as its lid stays open."


@contextmanager
def _awake(wanted: bool = True) -> Iterator[bool]:
    """Keep the Mac awake until the block ends, however it ends. Yields whether it is."""
    process = keep_awake() if wanted else None
    try:
        yield process is not None
    finally:
        if process is not None:
            process.terminate()


@contextmanager
def _stoppable(paths: Paths, done: str) -> Iterator[None]:
    """Around a run that can take hours: Ctrl-C and a waiting deploy end it with a line that says so, once
    what it saved is listed. ``done`` is what the run did with its files, such as bought."""
    try:
        yield
    except KeyboardInterrupt:
        _load_manifest(paths)
        typer.echo(f"Stopped. What was {done} is saved. Run the same command again to carry on.")
        raise typer.Exit(130) from None
    except DeployWaitingError as waiting:
        _load_manifest(paths)
        typer.echo(
            f"{waiting} What was {done} is saved. Run the same command again after the deploy to carry on.",
            err=True,
        )
        raise typer.Exit(1) from None


@dataclass(frozen=True)
class _Pace:
    """How fast one run calls the hosts. Only that run is paced so, not the other programs."""

    settings: Settings
    # For a host the run calls at a pace of its own: the least and the most seconds it waits after its
    # last request. Another program can call the host meanwhile, at the host's own pace.
    own: Mapping[str, tuple[float, float]] = field(default_factory=dict)

    def gap(self, name: str) -> float:
        """The seconds between two of the run's requests to a host, on average."""
        rule = self.settings.collectors.hosts[name]
        low, high = self.own.get(name, (rule.min_gap_seconds, rule.max_gap_seconds))
        return (low + high) / 2


def _own_gap(settings: Settings, name: str, gap: float | None) -> _Pace:
    """A run that waits ``gap`` seconds between two requests to one host, longer or shorter than the
    host's own gap. A shorter one stands in for it, also after another program's request."""
    if gap is None:
        return _Pace(settings)
    rule = settings.collectors.hosts[name]
    update = {
        "min_gap_seconds": min(rule.min_gap_seconds, gap),
        "max_gap_seconds": min(rule.max_gap_seconds, gap),
    }
    hosts = {**settings.collectors.hosts, name: rule.model_copy(update=update)}
    collectors = settings.collectors.model_copy(update={"hosts": hosts})
    return _Pace(settings.model_copy(update={"collectors": collectors}), {name: (gap, gap)})


def _fetcher(
    runtime: Runtime,
    clock: Clock | None = None,
    pace: _Pace | None = None,
    past_stops: Mapping[str, datetime] | None = None,
) -> Fetcher:
    clock = clock or new_clock()
    pace = pace or _Pace(runtime.settings)
    archive = Archive(runtime.paths, clock, written_by=runtime.checkout.commit)
    return Fetcher(runtime.paths, pace.settings, archive, new_transport(), clock, pace.own, past_stops)


def _load_manifest(paths: Paths) -> None:
    """Add the manifest rows for what was just saved. The files are safe whether or not this works."""
    try:
        load_pending(paths)
    except SwishError as error:
        typer.echo(
            "The files are saved, and their rows in the database's list of files are still to add: "
            f"{error} Then run `swish archive sync`."
        )


def _estimate(pace: _Pace, hosts: Counter[str]) -> str:
    """How many requests go to each host, and how long they take at the run's pace."""
    seconds = sum(count * (pace.gap(name) + _ANSWER_SECONDS) for name, count in hosts.items())
    listed = ", ".join(f"{count:,} from {name}" for name, count in sorted(hosts.items()))
    return f"{listed}. That takes {_minutes(seconds)}."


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


# A run that keeps going asks a host again this long after it blocked the run. While the host is still
# blocked, each try waits the next time in the list, and the last one is kept. A try that gets files
# through starts the list again. The NBA lets about 600 requests through before a block, at any pace, so
# how soon a run asks again is what sets the backfill's speed. Only this run asks that soon: the other
# programs, the live lanes among them, leave the host alone for the time in config/collectors.toml.
_BLOCK_WAITS_SECONDS = (600, 1200, 2400, 3600)
# A run asks again this long after the wait, so that the host's own stop is surely over.
_AFTER_BLOCK_SECONDS = 30
# The gap of a run paced with --gap is picked at random from the gap to this many seconds more.
_GAP_SPREAD_SECONDS = 2.0


def _paced(settings: Settings, hosts: Iterable[str], gap: float | None) -> _Pace:
    """The pace of one run: at least ``gap`` seconds between two requests to each of ``hosts``. A host
    whose own gap is longer keeps it."""
    own: dict[str, tuple[float, float]] = {}
    if gap is not None:
        for name in hosts:
            rule = settings.collectors.hosts[name]
            longest = max(rule.max_gap_seconds, gap + _GAP_SPREAD_SECONDS)
            own[name] = (max(rule.min_gap_seconds, gap), longest)
    return _Pace(settings, own)


@app.command("games")
def games_command(
    context: typer.Context,
    first: Annotated[str, typer.Option("--from", help="The first game date, such as 2026-11-09.")],
    last: Annotated[
        str | None, typer.Option("--to", help="The last game date. Without it, only the first date.")
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print the plan. Fetch nothing.")] = False,
    keep_going: Annotated[
        bool,
        typer.Option(
            "--keep-going",
            help="When a host blocks the run, wait until it may be asked again and carry on, slower "
            "each time, until every file has been tried. Ctrl-C stops it.",
        ),
    ] = False,
    gap: Annotated[
        float | None,
        typer.Option(
            "--gap",
            min=0,
            max=600,
            help="Wait at least this many seconds between two requests to a host, for this run only.",
        ),
    ] = None,
) -> None:
    """Fetch the eight files of every finished game in a range of dates.

    Dates are game dates in Eastern time. A file the archive already holds is not fetched again, so the
    command can be stopped and run again. Run `swish collect schedule` first: the games come from the
    newest saved schedule.
    """
    runtime: Runtime = context.obj
    paths = runtime.paths
    start = _day(first, "--from")
    end = _day(last, "--to") if last is not None else start
    if end < start:
        raise CollectorError(f"--to {end} is before --from {start}.")
    clock = ends_for_a_deploy(paths, new_clock())

    with _awake(keep_going and not dry_run) as awake, _stoppable(paths, "fetched"):
        _fetch_rounds(
            runtime, clock, start, end, dry_run=dry_run, keep_going=keep_going, gap=gap, awake=awake
        )


def _fetch_rounds(
    runtime: Runtime,
    clock: Clock,
    start: date,
    end: date,
    *,
    dry_run: bool,
    keep_going: bool,
    gap: float | None,
    awake: bool,
) -> None:
    """Fetch the files of the games from ``start`` to ``end``. With ``keep_going``, wait out each block and
    fetch what is left in another round."""
    from swish.collectors.sources import games

    paths = runtime.paths
    span = f"{start}" if start == end else f"{start} to {end}"
    # The stops this run made and waited its own time for. They hold for every other program.
    past_stops: dict[str, datetime] = {}
    rounds = 0
    # How many tries in a row have found a host still blocked.
    still_blocked = 0
    while True:
        rounds += 1
        plan = games.plan(paths, start, end)
        if not plan.schedules:
            raise CollectorError("No schedule is saved yet. Run `swish collect schedule` first.")
        if rounds == 1:
            for each in plan.schedules:
                if each.fetched_at is not None:
                    typer.echo(f"Schedule: {each.season}, fetched {_local(each.fetched_at)}.")
        if not plan.games and not plan.not_finished:
            typer.echo(
                f"The saved schedules list no games for {span}. For a past season, run "
                "`swish collect schedule --season 2025-26` with that season first."
            )
            return

        jobs = plan.jobs
        hosts = sorted({job.request.host for job in jobs})
        pace = _paced(runtime.settings, hosts, gap)
        gone = f", {plan.unavailable:,} unavailable at the NBA" if plan.unavailable else ""
        typer.echo(
            f"{span}: {_many(len(plan.games), 'finished game')}, "
            f"{_many(len(jobs) + plan.held + plan.unavailable, 'file')}. "
            f"{plan.held:,} already saved{gone}, {len(jobs):,} to fetch."
        )
        if jobs:
            typer.echo(f"  {_estimate(pace, Counter(job.request.host for job in jobs))}")
        if plan.not_finished and rounds == 1:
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
        if awake and rounds == 1:
            typer.echo(_AWAKE_LINE)

        began = clock.now()
        outcomes, stopped, made = _fetch_games(runtime, pace, clock, plan.games, jobs, past_stops)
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
        # A stop that ended while the other hosts' files were fetched has left files untried all the same.
        blocked = {outcome.job.request.host for outcome in outcomes if outcome.result is Result.STOPPED}
        blocked |= set(stopped)
        if keep_going and blocked:
            now = clock.now()
            saved = counts[Result.SAVED]
            still_blocked = 0 if saved else min(still_blocked + 1, len(_BLOCK_WAITS_SECONDS) - 1)
            past_stops.update(made)
            # A stop that another program made is waited out.
            others = [until for name, until in stopped.items() if made.get(name) != until]
            again = max([now + timedelta(seconds=_BLOCK_WAITS_SECONDS[still_blocked]), *others])
            again += timedelta(seconds=_AFTER_BLOCK_SECONDS)
            minutes = round((now - began).total_seconds() / 60)
            typer.echo(
                f"{' and '.join(sorted(blocked))} stopped answering at {_local(now)}, after "
                f"{_many(saved, 'file')} saved in {_many(minutes, 'minute')}. "
                f"Asking again at {_local(again)}."
            )
            if still_blocked:
                typer.echo("  The last try found it still blocked, so this wait is longer.")
            typer.echo("  Ctrl-C stops the run, and the same command carries on from there.")
            clock.sleep(max((again - clock.now()).total_seconds(), 0.0))
            continue
        for note in _stop_notes(stopped):
            typer.echo(note, err=True)
        if len(outcomes) > counts[Result.SAVED]:
            if not stopped:
                typer.echo("Run the same command again to fetch what is missing.")
            raise typer.Exit(1 if counts[Result.FAILED] or counts[Result.STOPPED] else 0)
        return


def _fetch_games(
    runtime: Runtime,
    pace: _Pace,
    clock: Clock,
    planned: Sequence["GamePlan"],
    jobs: Sequence[Job],
    past_stops: Mapping[str, datetime],
) -> tuple[list[Outcome], dict[str, datetime], dict[str, datetime]]:
    """Fetch one round of game files, with a line for each game as its last file ends. Returns how each
    file ended, the hosts that are being left alone, and those of them that this round stopped.

    A game none of whose files were tried, because its hosts are being left alone, gets no line: the
    summary counts them.
    """
    from swish.collectors.sources import games

    names = games.NAMES
    waiting = {game.game.game_id: len(game.jobs) for game in planned if game.jobs}
    ended: dict[str, list[Outcome]] = {game_id: [] for game_id in waiting}
    by_id = {game.game.game_id: game.game for game in planned}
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
        counts = Counter(outcome.result for outcome in ended[game_id])
        if counts[Result.STOPPED] == len(ended[game_id]):
            return
        game = by_id[game_id]
        parts = [f"{counts[result]} {word}" for result, word in _WORDS.items() if counts[result]]
        typer.echo(
            f"[{shown:>{len(str(total))}}/{total}] {game.day} {game.away:>3} at {game.home:<3}  "
            f"{', '.join(parts)}"
        )
        for each in ended[game_id]:
            if each.result in (Result.REJECTED, Result.FAILED):
                pull = each.job.pull
                typer.echo(f"      {names[pull.source, pull.endpoint]}: {each.detail}")

    fetcher = _fetcher(runtime, clock, pace, past_stops)
    try:
        outcomes = fetcher.run(jobs, report, on_retry=_retry_note)
    finally:
        # Also after Ctrl-C, so that what a stopped run saved is listed.
        _load_manifest(runtime.paths)
    return outcomes, fetcher.stopped(), fetcher.stops_made()


@app.command("audit")
def audit_command(
    context: typer.Context,
    first: Annotated[str, typer.Option("--from", help="The first game date, such as 2026-11-09.")],
    last: Annotated[
        str | None, typer.Option("--to", help="The last game date. Without it, only the first date.")
    ] = None,
    show_known: Annotated[
        bool, typer.Option("--all", help="Also list the findings the list of known gaps already has.")
    ] = False,
) -> None:
    """Read the saved game files in a range of dates and report what a check on one file can't see.

    It compares each play-by-play's final score with the box score's, looks for tracking box scores
    with zeros where statistics should be, names the files the archive has no good copy of, and holds
    the list of known gaps against the archive. Nothing is fetched and nothing is changed. It ends with
    exit code 1 when it finds something new. In dev it reads the live archive, which is the archive of
    record.
    """
    from swish.collectors import audit, gaps
    from swish.collectors.sources import games, schedule

    runtime: Runtime = context.obj
    # The audit reads the archive of record: in dev, the live archive.
    paths = runtime.paths.of_record()
    start = _day(first, "--from")
    end = _day(last, "--to") if last is not None else start
    if end < start:
        raise CollectorError(f"--to {end} is before --from {start}.")
    if not schedule.load_all(paths):
        raise CollectorError("No schedule is saved yet. Run `swish collect schedule` first.")
    span = f"{start}" if start == end else f"{start} to {end}"
    report = audit.audit(paths, start, end)
    typer.echo(f"{span}: {_many(report.games, 'finished game')}, {_many(report.files_read, 'file')} read.")

    def lines(findings: Sequence[audit.Finding]) -> None:
        for finding in findings:
            game = finding.game
            name = games.NAMES[finding.file.source, finding.file.endpoint]
            typer.echo(
                f"  {game.day} {game.away:>3} at {game.home:<3} {game.game_id}  {name}: {finding.problem}"
            )

    listed = paths.seeds_dir / gaps.SEED_FILE
    asked = runtime.settings.collectors.gaps.list_after_days
    by_itself = (
        f"The live daily run asks for each again once a day and, after {asked} days of asking, lists it "
        "as a gap by itself."
    )
    if report.new:
        typer.echo(f"New, {len(report.new):,}:")
        lines(report.new)
        typer.echo(
            f"  {by_itself} To list one sooner, look into it and, if it is the NBA's doing, add a row "
            f"for it to {listed} and run `swish db seed`."
        )
    absent = [lost for lost in report.missing if lost.collected]
    if absent:
        typer.echo(f"Missing, {len(absent):,}: the archive holds no good copy, and the list has no row.")
        for lost in absent:
            game = lost.game
            name = games.NAMES[lost.file.source, lost.file.endpoint]
            typer.echo(f"  {game.day} {game.away:>3} at {game.home:<3} {game.game_id}  {name}")
        typer.echo(f"  {by_itself}")
    never = sorted(
        {lost.game.game_id: lost.game.day for lost in report.missing if not lost.collected}.values()
    )
    if never:
        typer.echo(
            f"Never collected: {_many(len(never), 'finished game')} from {never[0]} to {never[-1]} "
            f"{'has' if len(never) == 1 else 'have'} no files at all. "
            f"`swish collect games --from {never[0]} --to {never[-1]}` fetches them."
        )
    if report.known:
        typer.echo(f"Known, {len(report.known):,}: each has a row in the list of known gaps.")
        if show_known:
            lines(report.known)
    if report.stale:
        typer.echo(f"Rows of the list that no longer hold, {len(report.stale):,}:")
        for each in report.stale:
            gap = each.gap
            name = games.NAMES.get((gap.source, gap.endpoint), f"{gap.source}/{gap.endpoint}")
            typer.echo(f"  {gap.game_date} {gap.game} {gap.game_id}  {name}: {each.why}")
        typer.echo(
            f"  Take each row out of {listed}, or correct it, and run `swish db seed`. A row swish listed "
            "by itself is taken off by the live daily run."
        )
    if report.clean and not absent:
        typer.echo("Nothing new.")
        return
    raise typer.Exit(1)


@app.command("gaps")
def gaps_command(context: typer.Context) -> None:
    """Show the game files that are missing or incomplete, and what swish is doing about each.

    It lists the files the live daily run is asking for again, with the days each has been asked for,
    and the files swish has added to the list of known gaps by itself. Then it makes the database's
    list of known gaps the whole list: the rows of the seed file and the ones swish listed. Nothing is
    fetched. In dev it reads the live archive, which is the archive of record.
    """
    from swish.collectors import audit, gaps, watch
    from swish.collectors.sources import games, schedule

    runtime: Runtime = context.obj
    paths = runtime.paths.of_record()
    rules = runtime.settings.collectors.gaps
    today = new_clock().now().astimezone(EASTERN).date()
    span = watch.window(schedule.load_all(paths), today)
    open_now = watch.open_files(paths, audit.audit(paths, *span)) if span is not None else []

    def name(source: str, endpoint: str) -> str:
        return games.NAMES.get((source, endpoint), f"{source}/{endpoint}")

    if span is None:
        typer.echo("No season is being played, so no game file is being asked for again.")
    elif not open_now:
        typer.echo(
            f"{span[0]} to {span[1]}: no game file is missing or incomplete without a row in the list."
        )
    else:
        typer.echo(
            f"{span[0]} to {span[1]}: {_many(len(open_now), 'game file')} missing or incomplete, asked for "
            f"again once a day and listed after {rules.list_after_days} days of asking:"
        )
        for each in open_now:
            game = each.game
            what = each.problem or (
                f"no good copy. The last answer was turned down: {each.turned_down}"
                if each.turned_down
                else "no good copy"
            )
            typer.echo(
                f"  {game.day} {game.away:>3} at {game.home:<3} {game.game_id}  "
                f"{name(each.file.source, each.file.endpoint)}: {what}  "
                f"[asked on {_many(len(each.asked_on), 'day')}]"
            )
        if watch.too_many(open_now, rules):
            typer.echo(
                f"  That is more than {rules.recheck_at_most}, the most the daily run asks for again in a "
                "day, so none is listed until a person has looked: this many at once is usually a change "
                "at the NBA or a mistake in a check."
            )
    by_itself = gaps.listed(paths)
    by_hand = gaps.load_seed(runtime.paths)
    typer.echo(
        f"The list of known gaps: {_many(len(by_hand.rows), 'row')} in the seed file, and "
        f"{_many(len(by_itself), 'file')} swish listed by itself."
    )
    for gap in by_itself:
        typer.echo(
            f"  {gap.game_date} {gap.game} {gap.game_id}  {name(gap.source, gap.endpoint)} ({gap.kind}), "
            f"listed {gap.checked_on}: {gap.reason}"
        )
    try:
        rows = gaps.sync_database(runtime.paths)
    except SwishError as error:
        typer.echo(f"The database's list of known gaps is still to load: {error}")
        raise typer.Exit(1) from None
    typer.echo(f"The database's list, ops.source_gaps, holds all {rows:,} rows.")


_STATUS_ORDER = ("done", "unchanged", "pending", "to come", "failed", "unavailable", "missed")

# What a person calls each collector's pulls, in the order a plan is summed up.
_KINDS = {
    "schedule": "schedule",
    "games": "game files",
    "injuries": "injury reports",
    "lineups": "lineups file",
    "referees": "referee page",
    "reference": "reference files",
    "transactions": "transaction log",
}
# The reference collector's rosters are polled every day, so a plan counts them on a line of their own.
_ROSTERS = "team rosters"
# The odds collector makes three kinds of call, told apart by their endpoint.
_ODDS_KINDS = {"odds": "game odds", "event_odds": "player props", "historical_odds": "odds buy-backs"}
_SPEND_HELP = (
    "Let this run spend Odds API credits. Without it, the dev copy plans and fetches no odds. "
    "The live copy always may."
)


def _kind(pull: PlannedPull) -> str:
    if pull.collector == "odds":
        return _ODDS_KINDS.get(pull.endpoint, pull.endpoint)
    if pull.collector == "reference" and pull.endpoint == "commonteamroster":
        return _ROSTERS
    return _KINDS.get(pull.collector, pull.collector)


def _odds_rules(runtime: Runtime, spend: bool) -> OddsSettings | None:
    """The odds rules, if this run may spend credits: the live copy always, the dev copy with --spend.

    Refuses to start a run that would spend without a key to spend with.
    """
    if not spend and runtime.environment is not Environment.LIVE:
        return None
    if runtime.settings.local.odds_api.key is None:
        raise CollectorError(
            f"{runtime.paths.settings_file} has no key for The Odds API. Add it there under [odds_api], "
            'as key = "...", and run this again.'
        )
    return runtime.settings.collectors.odds


def _credits_line(charged: int, left: "Credits | None", reserve: int) -> str:
    line = f"Credits: {charged:,} charged in this run"
    if left is None:
        return line + "."
    line += f". The Odds API says {left.remaining:,} remain, as of {_local(left.at)}"
    if left.remaining < reserve:
        line += f", which is under the reserve of {reserve:,}"
    return line + "."


def _odds_ahead(runtime: Runtime, day: date, now: datetime, rules: OddsSettings) -> list[PlannedPull]:
    """The odds pulls a day still has ahead of it, with every game taken to be listed by the books, so
    that the whole day can be priced before any of it is fetched. Empty on a day without games."""
    from swish.collectors import planner
    from swish.collectors.sources import schedule

    ahead = datetime.max.replace(tzinfo=now.tzinfo)
    pulls = planner.odds_pulls(runtime.paths, day, schedule.load_all(runtime.paths), rules, ahead)
    return [pull for pull in pulls if pull.expires_at is None or pull.expires_at > now]


def _odds_cost(pulls: list[PlannedPull]) -> str:
    """What a list of odds pulls costs, in a few words."""
    from swish.collectors import credits

    counts = credits.cost_of(pulls)
    lines, props = counts.get("game odds"), counts.get("player props")
    parts = []
    if lines is not None:
        parts.append(f"{_many(lines.calls, 'game-line call')} for {lines.planned:,} credits")
    if props is not None:
        parts.append(f"{_many(props.calls, 'prop call')} for up to {props.planned:,} credits")
    return " and ".join(parts)


def _left_out_note(runtime: Runtime, day: date, now: datetime) -> str | None:
    """What a run that may not spend says of the odds it leaves out. None on a day without games."""
    try:
        ahead = _odds_ahead(runtime, day, now, runtime.settings.collectors.odds)
    except SwishError:
        # A run that asks for no odds is not stopped by a fault in how they are set up.
        return None
    if not ahead:
        return None
    return (
        "Odds are left out, because this is the dev copy and --spend wasn't given. With it, the rest of "
        f"today's would be {_odds_cost(ahead)}."
    )


def _status_counts(statuses: Counter[str]) -> str:
    return ", ".join(f"{statuses[status]:,} {status}" for status in _STATUS_ORDER if statuses[status])


def _clock_time(when: datetime) -> str:
    """A time of day on this computer's clock, such as 5:15 PM."""
    return f"{when.astimezone():%-I:%M %p}"


def _what(pull: PlannedPull) -> str:
    """A planned pull in a few words, such as ``OKC at POR 2026-11-10 boxscorematchupsv3 (second pull)``,
    ``injury report 5:15 PM`` or ``LAL roster 2026-27``."""
    if pull.collector == "odds" and pull.slot_at is not None:
        if pull.endpoint == "historical_odds":
            return f"game odds of {_local(pull.slot_at)}, bought back"
        if pull.game_id is not None and pull.label is not None:
            return f"{pull.label.split('_')[0].replace('-at-', ' at ')} props {_clock_time(pull.slot_at)}"
        return f"game odds {_clock_time(pull.slot_at)}"
    if pull.game_id is not None and pull.label is not None:
        teams = pull.label.split("_")[0].replace("-at-", " at ")
        second = " (second pull)" if pull.reason == "repull" else ""
        again = " (asked for again)" if pull.reason in ("recheck", "reask") else ""
        return f"{teams} {pull.game_date} {pull.endpoint}{second}{again}"
    if pull.collector == "reference":
        from swish.collectors.sources import reference

        return reference.what(pull)
    kind = _KINDS.get(pull.collector, f"{pull.source}/{pull.endpoint}").removesuffix("s")
    return f"{kind} {_clock_time(pull.slot_at)}" if pull.timed and pull.slot_at is not None else kind


def _standing_word(pull: PlannedPull, standing: "Standing", now: datetime) -> str:
    """A pull's status, with a pull that isn't due yet called ``to come``."""
    if standing.status.value == "pending" and pull.due_at > now:
        return "to come"
    return standing.status.value


def _kind_lines(
    pulls: Iterable[PlannedPull], standings: Mapping[str, "Standing"], now: datetime
) -> list[str]:
    """One line for each kind of pull: how many there are and where they stand."""
    counts: dict[str, Counter[str]] = {}
    for pull in pulls:
        counts.setdefault(_kind(pull), Counter())[_standing_word(pull, standings[pull.key], now)] += 1
    known = [*_KINDS.values(), _ROSTERS, *_ODDS_KINDS.values()]
    order = [*known, *sorted(set(counts) - set(known))]
    return [
        f"  {kind:<15} {sum(counts[kind].values()):>4}: {_status_counts(counts[kind])}"
        for kind in order
        if kind in counts
    ]


def _outcome_words(outcome: Outcome) -> str:
    """How one pull ended, for a person: saved, unchanged, not there, turned down, failed or not tried."""
    if outcome.result is Result.SAVED:
        cost = outcome.headers.get("x-requests-last")
        return f"saved, {cost} credits" if outcome.job.pull.source == "odds_api" and cost else "saved"
    if outcome.result is Result.UNCHANGED:
        return "unchanged"
    if outcome.result is Result.REJECTED:
        return f"turned down: {outcome.detail}"
    if outcome.absent:
        return "not there"
    return "not tried" if outcome.result is Result.STOPPED else f"failed: {outcome.detail}"


def _load_logs(runtime: Runtime, clock: Clock, days: list[date] | None = None) -> None:
    """Bring the manifest and the pull log up to date. The files are safe whether or not this works."""
    from swish.collectors import pull_log

    try:
        try:
            load_pending(runtime.paths)
        except PendingError as error:
            typer.echo(str(error))  # The pull log is loaded all the same.
        pull_log.load(runtime.paths, runtime.settings.collectors.daily, clock.now(), days)
    except SwishError as error:
        typer.echo(
            f"The files and plans are saved, and the database's logs are still to load: {error} "
            "Then run `swish collect load-logs`."
        )


def _load_gaps(runtime: Runtime) -> None:
    """Make the database's list of known gaps the whole list, with the rows swish listed by itself.
    The list's files are safe whether or not this works."""
    from swish.collectors import gaps

    try:
        gaps.sync_database(runtime.paths)
    except SwishError as error:
        typer.echo(f"The database's list of known gaps is still to load: {error}")


@app.command("daily")
def daily_command(
    context: typer.Context,
    first: Annotated[
        str | None,
        typer.Option(
            "--from", help="Plan from this day on, such as 2026-11-12, and not from the first open day."
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the plan. Fetch and write nothing.")
    ] = False,
    spend: Annotated[bool, typer.Option("--spend", help=_SPEND_HELP)] = False,
) -> None:
    """The daily run: the schedule, last night's games, second pulls, the team rosters, and whatever an
    earlier day owes.

    It plans each day from the first one that isn't complete up to today and fetches what is due and
    not done. After a gap it catches up in date order. Running it twice costs one schedule request.
    On the weekly day in config/collectors.toml it also fetches the reference files that change slowly.

    When it may spend credits, it also puts today's odds snapshots into the plan for the timed run, and
    buys back each labeled game-line snapshot that yesterday missed, at 30 credits each.
    """
    from swish.collectors import credits, daily, planner, plans, watch
    from swish.collectors.daily import DayWork, RunReport
    from swish.collectors.sources import games, odds

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.daily
    timed_rules = runtime.settings.collectors.timed
    odds_rules = _odds_rules(runtime, spend)
    clock = new_clock()
    fetcher = _fetcher(runtime, clock)
    start = _day(first, "--from") if first is not None else None

    earlier = [day for day in plans.days(paths) if day < planner.collecting_day(clock.now(), rules)]
    names = games.NAMES

    def its_own(work: DayWork, report: RunReport) -> list[PlannedPull]:
        """The pulls of a day that this run looks after. Today's timed pulls belong to the timed run."""
        return [pull for pull in work.plan.pulls if not (pull.timed and work.day == report.today)]

    def show_plan(report: RunReport) -> None:
        report_time = clock.now()
        outcome = report.schedule
        if outcome is not None and outcome.companion is not None and outcome.done:
            word = "fetched" if outcome.result is Result.SAVED else "unchanged since"
            typer.echo(f"Schedule: {word} {_local(outcome.companion.fetched_at)}.")
        elif outcome is not None:
            what = (
                "that came back was turned down"
                if outcome.result is Result.REJECTED
                else "could not be fetched"
            )
            typer.echo(f"The schedule {what}: {outcome.detail}. The last saved copy is used.")
        why = "as asked" if start is not None else "the first day that isn't complete"
        if report.first_day != report.today:
            typer.echo(f"Collecting day {report.today}. Starting from {report.first_day}, {why}.")
        elif earlier:
            typer.echo(f"Collecting day {report.today}. Every day before it is complete.")
        else:
            typer.echo(f"Collecting day {report.today}, the first day with a plan.")
        hosts: Counter[str] = Counter()
        for work in report.days:
            own = its_own(work, report)
            standing = Counter(work.before[pull.key].status.value for pull in own)
            typer.echo(
                f"  {work.day}  {_many(len(own), 'pull'):>10}: {_status_counts(standing)}. "
                f"{len(work.to_fetch):,} to fetch."
            )
            files = [pull for pull in work.plan.pulls if pull.collector == games.COLLECTOR]
            for label, reason in (("last night's games", "scheduled"), ("second pulls", "repull")):
                played: dict[date, set[str]] = {}
                for pull in files:
                    if pull.game_id is not None and pull.game_date is not None and pull.reason == reason:
                        played.setdefault(pull.game_date, set()).add(pull.game_id)
                for game_day, game_ids in sorted(played.items()):
                    these = [pull for pull in files if (pull.game_date, pull.reason) == (game_day, reason)]
                    fetching = {pull.pull_id for pull in work.to_fetch}
                    open_pulls = [pull for pull in these if not work.before[pull.key].status.final]
                    skipped = [pull for pull in open_pulls if pull.pull_id not in fetching]
                    served = sum(1 for pull in skipped if work.before[pull.key].due(report_time))
                    line = (
                        f"      {label}, played {game_day}: {_many(len(game_ids), 'game')}, "
                        f"{_many(len(open_pulls) - len(skipped), 'file')} to fetch"
                    )
                    if served:
                        line += f", {served:,} more fetched for an earlier day in this run"
                    if len(skipped) > served:
                        line += f", {len(skipped) - served:,} waiting to be tried again"
                    typer.echo(line)
            for reason, label in (
                (watch.RECHECK, "game files that are missing or incomplete, asked for again"),
                (watch.REASK, "game files listed as unavailable, asked for again after a long while"),
            ):
                asking = sum(1 for pull in work.to_fetch if pull.reason == reason)
                if asking:
                    typer.echo(f"      {label}: {asking:,} to fetch")
            for kind, count in sorted(
                Counter(
                    _kind(pull)
                    for pull in work.to_fetch
                    if pull.collector in ("reference", "transactions") and not pull.timed
                ).items(),
                reverse=True,
            ):
                typer.echo(f"      {kind}: {count:,} to fetch")
            late = Counter(_kind(pull) for pull in work.to_fetch if pull.timed)
            for kind, count in sorted(late.items()):
                typer.echo(f"      {kind} that were not fetched on the day: {count:,} to fetch")
            bought = credits.cost_of([pull for pull in work.to_fetch if pull.reason == "buy_back"])
            for each in bought.values():
                typer.echo(
                    f"      labeled odds snapshots that were missed, to buy back: {each.calls:,}, for "
                    f"{each.planned:,} credits"
                )
            if len(own) < len(work.plan.pulls):
                typer.echo(
                    f"      {len(work.plan.pulls) - len(own):,} timed pulls through the day are left to "
                    "`swish collect timed`"
                )
            hosts.update(planner.host_of(pull) for pull in work.to_fetch)
        if hosts:
            typer.echo(
                f"{_many(sum(hosts.values()), 'pull')} to fetch: {_estimate(_Pace(runtime.settings), hosts)}"
            )
        if odds_rules is None:
            note = _left_out_note(runtime, report.today, report_time)
            if note is not None:
                typer.echo(note)

    # A game's line is printed once all of its pulls in this run have ended, as `collect games` does.
    waiting: Counter[tuple[date, str, str]] = Counter()
    ended: dict[tuple[date, str, str], list[tuple[PlannedPull, Outcome]]] = {}
    total = 0
    shown = 0

    def count_games(report: RunReport) -> None:
        nonlocal total
        show_plan(report)
        for work in report.days:
            for pull in work.to_fetch:
                if pull.game_id is not None:
                    waiting[work.day, pull.game_id, pull.reason] += 1
        total = len(waiting)

    def show(day: date, pull: PlannedPull, outcome: Outcome) -> None:
        nonlocal shown
        if pull.game_id is None:
            if pull.reason == "buy_back":
                typer.echo(f"  {_what(pull)}: {_outcome_words(outcome)}")
            elif outcome.result in (Result.REJECTED, Result.FAILED) and not outcome.absent:
                typer.echo(f"  {_what(pull)}: {outcome.detail}")
            return
        key = (day, pull.game_id, pull.reason)
        ended.setdefault(key, []).append((pull, outcome))
        if len(ended[key]) < waiting[key]:
            return
        shown += 1
        counts = Counter(each.result for _, each in ended[key])
        parts = [f"{counts[result]} {word}" for result, word in _WORDS.items() if counts[result]]
        teams = (pull.label or "").split("_")[0].split("-at-")
        away, home = (teams[0], teams[1]) if len(teams) == 2 else ("?", "?")
        second = "  second pull" if pull.reason == "repull" else ""
        if pull.reason in (watch.RECHECK, watch.REASK):
            second = "  asked for again"
        typer.echo(
            f"[{shown:>{len(str(total))}}/{total}] {pull.game_date} {away:>3} at {home:<3}  "
            f"{', '.join(parts)}{second}"
        )
        for each_pull, each in ended[key]:
            if each.result in (Result.REJECTED, Result.FAILED):
                typer.echo(f"      {names[each_pull.source, each_pull.endpoint]}: {each.detail}")

    report = daily.run(
        paths, rules, fetcher, clock, start=start, dry_run=dry_run, report=show, on_retry=_retry_note,
        on_plan=count_games, timed=timed_rules, odds_rules=odds_rules,
        reference_rules=runtime.settings.collectors.reference,
        gap_rules=runtime.settings.collectors.gaps,
    )  # fmt: skip
    if dry_run:
        typer.echo("Dry run: nothing was fetched and no plan was written.")
        return

    # A report the NBA never issued is an answer, not a failure.
    not_there = sum(1 for outcome in report.outcomes if outcome.absent)
    counts = Counter(outcome.result for outcome in report.outcomes if not outcome.absent)
    if report.outcomes:
        typer.echo(
            f"{_many(len(report.outcomes), 'pull')}: "
            + ", ".join(f"{counts[result]:,} {word}" for result, word in _WORDS.items())
            + (f", {not_there:,} not there" if not_there else "")
            + "."
        )
    else:
        typer.echo("Nothing to fetch.")
    if report.charged:
        typer.echo(
            _credits_line(
                report.charged, odds.read_credits(paths), runtime.settings.collectors.odds.reserve_credits
            )
        )
    for work in report.days:
        own = its_own(work, report)
        standings = [report.after[work.day][pull.key] for pull in own]
        after = Counter(standing.status.value for standing in standings)
        if work.day in report.complete:
            state = "complete"
        elif not all(standing.status.final for standing in standings):
            state = "still open"
        elif not work.plan.settled:
            state = "not settled, so a later run may add pulls"
        else:
            state = "done but for the timed pulls"
        typer.echo(f"  {work.day}  {state}: {_status_counts(after)}")
    asked = runtime.settings.collectors.gaps.list_after_days
    for gap in report.settled.listed:
        typer.echo(
            f"Listed as a gap after {asked} days of asking: {gap.game_date} {gap.game}, "
            f"{names.get((gap.source, gap.endpoint), gap.endpoint)} ({gap.kind}). {gap.reason}"
        )
    for gap in report.settled.replaced:
        typer.echo(
            f"The NBA answered with a file it didn't have before, and it is listed as {gap.kind} now: "
            f"{gap.game_date} {gap.game}, {names.get((gap.source, gap.endpoint), gap.endpoint)}. {gap.reason}"
        )
    for gap in report.settled.withdrawn:
        typer.echo(
            f"Taken off the list of known gaps: {gap.game_date} {gap.game}, "
            f"{names.get((gap.source, gap.endpoint), gap.endpoint)}. The NBA has repaired it."
        )
    for problem in dict.fromkeys(report.gap_problems):
        typer.echo(
            "The watch on game files couldn't do its work, so no file was asked for again or listed as a "
            f"gap by this run. The rest of the run went ahead. {problem}",
            err=True,
        )
    if report.settled.held_back:
        typer.echo(
            f"{_many(report.settled.held_back, 'game file')} had been asked for on {asked} days and "
            f"{'was' if report.settled.held_back == 1 else 'were'} not listed as a gap, because more than "
            f"{runtime.settings.collectors.gaps.recheck_at_most} files are missing or incomplete at once. "
            "`swish collect gaps` shows them."
        )
    _load_logs(runtime, clock, [work.day for work in report.days])
    _load_gaps(runtime)
    for note in _stop_notes(fetcher.stopped()):
        typer.echo(note, err=True)
    schedule_failed = report.schedule is not None and not report.schedule.done
    # For the run log, when a lane started this: what was fetched, and for which days.
    words = [f"{counts[result]:,} {word}" for result, word in _WORDS.items() if counts[result]]
    if schedule_failed:
        words.insert(0, "the schedule could not be fetched")
    if report.charged:
        words.append(f"{report.charged:,} credits")
    if report.days:
        from_day, to_day = report.days[0].day, report.days[-1].day
        words.append(f"for {from_day}" if from_day == to_day else f"for {from_day} to {to_day}")
    report_run(rows=counts[Result.SAVED], message=", ".join(words) or "nothing to fetch")
    if schedule_failed or counts[Result.FAILED] or counts[Result.STOPPED]:
        raise typer.Exit(1)


def _host_of(pull: PlannedPull) -> str:
    from swish.collectors import planner

    return planner.host_of(pull)


@app.command("plan")
def plan_command(
    context: typer.Context,
    day: Annotated[
        str | None, typer.Option("--date", help="The collecting day, such as 2026-11-18. Today without it.")
    ] = None,
    everything: Annotated[
        bool, typer.Option("--all", help="List every pull, not only the open ones.")
    ] = False,
) -> None:
    """Show a day's plan: its pulls and where each one stands. Nothing is fetched or changed."""
    from swish.collectors import planner, plans

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.daily
    now = new_clock().now()
    wanted = _day(day, "--date") if day is not None else planner.collecting_day(now, rules)
    plan = plans.read_plan(paths, wanted)
    if plan is None:
        have = plans.days(paths)
        span = f" Plans run from {have[0]} to {have[-1]}." if have else " No day has a plan yet."
        typer.echo(f"{wanted} has no plan.{span} `swish collect daily` writes them.")
        return
    standings = planner.standings(paths, plan, rules, now)
    start = planner.day_start(wanted, rules)
    typer.echo(
        f"Plan for {wanted}, the collecting day that starts {_local(start)}. "
        f"Written {_local(plan.written_at)}."
    )
    counts = Counter(_standing_word(pull, standings[pull.key], now) for pull in plan.pulls)
    state = "complete" if plan.settled and all(each.status.final for each in standings.values()) else "open"
    if not plan.settled:
        state = "not settled: a later run may add pulls"
    typer.echo(f"  {_many(len(plan.pulls), 'pull')}: {_status_counts(counts)}. The day is {state}.")
    if any(pull.timed for pull in plan.pulls):
        for line in _kind_lines(plan.pulls, standings, now):
            typer.echo(f"  {line}")
    hidden = 0
    for pull in plan.pulls:
        standing = standings[pull.key]
        word = _standing_word(pull, standings[pull.key], now)
        # Without --all, only what needs a look: not what is done, and not what isn't due yet.
        if word in ("done", "unchanged", "to come") and not everything:
            continue
        # A day nothing ran on has a missed poll for every few minutes. The lines above count them.
        if word == "missed" and pull.timed and not everything:
            hidden += 1
            continue
        line = f"  {pull.pull_id:>7}  {word:<11}  {_what(pull)}"
        if standing.attempts:
            line += f"  {_many(standing.attempts, 'try', 'tries')}"
        if standing.last_error:
            line += f": {standing.last_error}"
        if word != "to come" and standing.next_try_at is not None and standing.next_try_at > now:
            line += f". Next try {_local(standing.next_try_at)}"
        typer.echo(line)
    if hidden:
        typer.echo(f"  The {_many(hidden, 'missed timed pull')} are counted above. --all lists each one.")


def _timed_lines(report: "TimedReport", now: datetime, told: set[str] | None = None) -> list[str]:
    """One line for each pull a timed run tried or left, with when it is tried next.

    ``told`` holds the pulls already said to be left, so a watch says it once for each.
    """
    lines = []
    for pull, outcome in report.ended:
        line = f"  {_clock_time(now)}  {_what(pull):<26}  {_outcome_words(outcome)}"
        standing = report.after[pull.key]
        if standing.status.value == "unavailable":
            line += ", and it is now marked unavailable"
        elif not standing.status.final and standing.next_try_at is not None:
            if standing.next_try_at > now:
                line += f". Next try {_clock_time(standing.next_try_at)}"
            else:
                line += ". A later run tries it again"
        lines.append(line)
    notes = [
        (pull, f"left for a later run: {_host_of(pull)} can't be asked again yet") for pull in report.left
    ]
    notes += [
        (pull, "not asked for: The Odds API's game lines don't list this game") for pull in report.unlisted
    ]
    if report.credits is not None:
        short = f"held back: {report.credits.remaining:,} credits remain, which is under the reserve"
        notes += [(pull, short) for pull in report.held]
    for pull, note in notes:
        if told is not None:
            if pull.key in told:
                continue
            told.add(pull.key)
        lines.append(f"  {_clock_time(now)}  {_what(pull):<26}  {note}")
    return lines


def _timed_plan_line(report: "TimedReport") -> str:
    kinds = Counter(_kind(pull) for pull in report.timed)
    listed = ", ".join(f"{count:,} of the {kind}" for kind, count in kinds.items()) or "none"
    return f"Collecting day {report.today}. Timed pulls: {listed}."


@app.command("timed")
def timed_command(
    context: typer.Context,
    watch: Annotated[
        bool,
        typer.Option("--watch", help="Keep going, fetching each pull as it comes due, until the last tip."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print what is due now and what it costs. Fetch and write nothing."),
    ] = False,
    spend: Annotated[bool, typer.Option("--spend", help=_SPEND_HELP)] = False,
    no_load: Annotated[
        bool,
        typer.Option(
            "--no-load",
            help="Leave the database alone: save the files and don't load its logs. The fetch lane "
            "runs it this way, so a timed pull never waits for the database.",
        ),
    ] = False,
) -> None:
    """Fetch the pulls that are due at this minute: injury reports, the lineups file, the referee page,
    and the odds and prop snapshots.

    One run fetches whatever of today's timed pulls is due and ends, which is what cron will start
    every minute. With --watch it stays open and does the same whenever a pull comes due, until the
    day's last poll has run out. Leave that running in a Terminal window on a game day.

    Odds cost credits. The dev copy leaves them out unless --spend is given, and --dry-run says what
    they would cost.
    """
    from swish.collectors import credits, timed
    from swish.collectors.sources import odds
    from swish.collectors.timed import TimedReport

    if watch and dry_run:
        raise CollectorError("--watch and --dry-run can't be used together.")
    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.daily
    timed_rules = runtime.settings.collectors.timed
    odds_rules = _odds_rules(runtime, spend)
    clock = ends_for_a_deploy(paths, new_clock()) if watch else new_clock()
    fetcher = _fetcher(runtime, clock)
    problems = 0
    charged = 0
    told: set[str] | None = set() if watch else None

    def show(report: TimedReport) -> None:
        nonlocal problems, charged
        for line in _timed_lines(report, clock.now(), told):
            typer.echo(line)
        charged += report.charged
        problems += sum(
            1
            for _, outcome in report.ended
            if outcome.result in (Result.FAILED, Result.STOPPED) and not outcome.absent
        )

    def sum_up(report: TimedReport) -> None:
        for line in _kind_lines(report.timed, report.after, clock.now()):
            typer.echo(line)
        if odds_rules is not None and (charged or report.credits is not None):
            typer.echo(_credits_line(charged, report.credits, odds_rules.reserve_credits))

    def odds_note(today: date) -> None:
        """Say whether odds are on, and what the rest of the day's cost."""
        if odds_rules is None:
            note = _left_out_note(runtime, today, clock.now())
            if note is not None:
                typer.echo(note)
            return
        ahead = _odds_ahead(runtime, today, clock.now(), odds_rules)
        if ahead:
            typer.echo(f"Odds are on. The rest of today's are {_odds_cost(ahead)}.")

    if not watch:
        report = timed.run(paths, rules, timed_rules, fetcher, clock, odds_rules=odds_rules, dry_run=dry_run)
        typer.echo(_timed_plan_line(report))
        if report.busy:
            typer.echo("Another timed run is still working, so this one did nothing.")
            return
        typer.echo(f"{_many(len(report.due), 'pull')} due now.")
        if dry_run:
            for pull in report.due:
                cost = f", up to {odds.cost(pull):,} credits" if pull.collector == "odds" else ""
                typer.echo(f"  {_what(pull)}{cost}")
            now_cost = sum(each.planned for each in credits.cost_of(report.due).values())
            if now_cost:
                typer.echo(f"The odds pulls due now cost up to {now_cost:,} credits.")
            odds_note(report.today)
            typer.echo("Dry run: nothing was fetched and no plan was written.")
            return
        show(report)
        sum_up(report)
        if report.unpaid:
            are = "is" if len(report.unpaid) == 1 else "are"
            typer.echo(
                f"{_many(len(report.unpaid), 'odds pull')} in the plan {are} due and left out, because "
                "this is the dev copy and --spend wasn't given."
            )
        if report.next_at is None:
            typer.echo("No more timed pulls are due today.")
        else:
            typer.echo(f"The next pull is due at {_clock_time(max(report.next_at, clock.now()))}.")
        if not no_load:
            _load_logs(runtime, clock, [report.today])
        for note in _stop_notes(fetcher.stopped()):
            typer.echo(note, err=True)
        _tell_the_lane(report, problems)
        if problems:
            raise typer.Exit(1)
        return

    def started(report: TimedReport, until: datetime) -> None:
        typer.echo(_timed_plan_line(report))
        if report.polls_end_at is not None and odds_rules is not None:
            # The closing snapshots are planned once the books have listed the games, usually for ten
            # minutes after the NBA's listed time.
            typer.echo(
                f"Watching until the last game's closing odds are in, shortly after {_clock_time(until)}. "
                "Ctrl-C stops it sooner."
            )
        elif report.polls_end_at is not None:
            typer.echo(
                f"Watching until {_clock_time(until)}, just after the last game tips off. "
                "Ctrl-C stops it sooner."
            )
        else:
            typer.echo(
                f"No game today has a tip time, so only injury reports are due. Watching until "
                f"{_local(until)}, when the collecting day ends. Ctrl-C stops it sooner."
            )
        odds_note(report.today)
        if awake:
            typer.echo(_AWAKE_LINE)

    runs: list[TimedReport] = []

    def each(report: TimedReport) -> None:
        runs.append(report)
        show(report)

    code = 0
    with _awake() as awake:
        try:
            timed.watch(
                paths, rules, timed_rules, fetcher, clock,
                odds_rules=odds_rules, on_start=started, on_run=each,
            )  # fmt: skip
            typer.echo("The watch is over.")
        except KeyboardInterrupt:
            typer.echo("\nStopped.")
            code = 130
        except DeployWaitingError as waiting:
            typer.echo(f"{waiting}", err=True)
            code = 1
    if runs:
        # Where the day stands now, worked out afresh, since the last run may be a while ago.
        final = timed.run(paths, rules, timed_rules, fetcher, clock, odds_rules=odds_rules, dry_run=True)
        sum_up(final)
        to_come = [
            pull
            for pull in final.timed
            if _standing_word(pull, final.after[pull.key], clock.now()) == "to come"
            and (odds_rules is not None or pull.collector != "odds")
        ]
        if any(pull.expires_at is not None for pull in to_come):
            # Stopped before the last tip: polls are still ahead, and each is lost once its time passes.
            typer.echo(f"{_many(len(to_come), 'pull')} are still to come. Run this again to carry on.")
        elif to_come:
            typer.echo(
                f"The {_many(len(to_come), 'injury report')} still to come can be fetched by running this "
                "again, or are caught up by tomorrow's `swish collect daily`."
            )
        if not no_load:
            _load_logs(runtime, clock, [runs[0].today])
    for note in _stop_notes(fetcher.stopped()):
        typer.echo(note, err=True)
    if code:
        raise typer.Exit(code)


def _tell_the_lane(report: "TimedReport", problems: int) -> None:
    """Tell the lane that started this run what it did, for the run log. A run that saved nothing, spent
    nothing and had no trouble says nothing, so a quiet minute leaves no line there. A file that isn't
    there yet is no trouble, and isn't counted."""
    results = Counter(outcome.result for _, outcome in report.ended if not outcome.absent)
    saved = results[Result.SAVED]
    if not saved and not problems and not report.charged:
        return
    words = [f"{count} {_WORDS.get(result, result.value)}" for result, count in results.items()]
    if report.charged:
        words.append(f"{report.charged:,} credits")
    report_run(rows=saved, message=", ".join(words))


def _before(earlier: datetime | None, start: datetime) -> str:
    """How long before a game's start a snapshot was saved, such as 0:58 before."""
    if earlier is None:
        return "none"
    seconds = int((start - earlier).total_seconds())
    return f"{seconds // 60}:{seconds % 60:02d} before"


@app.command("credits")
def credits_command(
    context: typer.Context,
    day: Annotated[
        str | None, typer.Option("--date", help="The collecting day, such as 2026-11-18. Today without it.")
    ] = None,
) -> None:
    """Show a day's Odds API credits: what its calls were planned to cost and what they were charged,
    and how close each game's closing snapshot came to its start. Nothing is fetched or changed."""
    from swish.collectors import credits, planner
    from swish.collectors.sources import odds

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.daily
    reserve = runtime.settings.collectors.odds.reserve_credits
    now = new_clock().now()
    wanted = _day(day, "--date") if day is not None else planner.collecting_day(now, rules)
    left = odds.read_credits(paths)
    if left is not None:
        under = ", which is under" if left.remaining < reserve else ". That is above"
        typer.echo(
            f"The Odds API says {left.remaining:,} credits remain and {left.used:,} are used, as of "
            f"{_local(left.at)}{under} the reserve of {reserve:,}."
        )
    else:
        typer.echo("No odds call has been made from this copy yet, so the credits remaining aren't known.")
    found = credits.day_credits(paths, wanted, rules, now)
    if found is None or not found.kinds:
        typer.echo(f"{wanted} has no odds pulls in its plan.")
        return
    typer.echo(f"Odds calls of {wanted}:")
    for each in found.kinds:
        most = "up to " if each.kind == "player props" else ""
        statuses = Counter({status.value: count for status, count in each.statuses.items()})
        typer.echo(
            f"  {each.kind:<15} {_many(each.calls, 'call'):>9}, {most}{each.planned:,} credits planned, "
            f"{each.charged:,} charged: {_status_counts(statuses)}"
        )
    lines = next((each for each in found.kinds if each.kind == "game odds"), None)
    if lines is not None and lines.planned_so_far:
        plan = lines.planned_so_far
        off = (lines.charged - plan) / plan
        gap = "which is the plan" if off == 0 else f"{abs(off):.0%} {'over' if off > 0 else 'under'} the plan"
        whose = "" if plan == lines.planned else " for the calls whose time has come"
        typer.echo(f"Game odds were charged {lines.charged:,} of the {plan:,} credits planned{whose}, {gap}.")
    over = [each for each in found.closings if each.starts_at <= now]
    if not over:
        return
    typer.echo("The last snapshots before each game's start:")
    late = 0
    for closing in over:
        game, start = closing.game, closing.starts_at
        whose = "the books' time" if closing.from_books else "the NBA's time, as the books never listed it"
        close = closing.lines_at is not None and (start - closing.lines_at).total_seconds() <= 300
        late += not close
        typer.echo(
            f"  {game.away:>3} at {game.home:<3}  starts {_clock_time(start)} ({whose})  "
            f"game odds {_before(closing.lines_at, start)}, props {_before(closing.props_at, start)}"
        )
    if late:
        typer.echo(
            f"{_many(late, 'game')} of {len(over)} had no game-odds snapshot in the five minutes before "
            "the start."
        )
    else:
        typer.echo("Every game has a game-odds snapshot from the five minutes before its start.")


@app.command("load-logs")
def load_logs_command(
    context: typer.Context,
    changed: Annotated[
        bool,
        typer.Option(
            "--changed",
            help="Load the pull log only for the days whose plan or record of tries has changed since "
            "the last load. The react lane runs it this way every minute.",
        ),
    ] = False,
) -> None:
    """Bring the database's two logs up to date: the list of archive files and the pull log.

    The collectors write files, never the database, so this is what makes their work show up there.
    Safe to run at any time. `swish collect daily` runs it when it finishes. If a saved file can't be
    listed, everything else is loaded first, and then the command fails and names it.
    """
    from swish.collectors import pull_log, queries
    from swish.db import visit

    runtime: Runtime = context.obj
    left_out: PendingError | None = None
    try:
        files = load_pending(runtime.paths)
    except PendingError as error:
        files, left_out = error.handled, error
    if changed:
        pulls = pull_log.load_changed(runtime.paths, runtime.settings.collectors.daily, new_clock().now())
        typer.echo(f"{_many(files, 'new file')} added to the list of archive files.")
        typer.echo(f"{_many(pulls, 'pull')} brought up to date in the pull log.")
    else:
        pulls = pull_log.load(runtime.paths, runtime.settings.collectors.daily, new_clock().now())
        typer.echo(f"{_many(files, 'new file')} added to the list of archive files.")
        with visit(runtime.paths) as db:
            counts = Counter(dict(db.execute(queries.COUNT_PULLS_BY_STATUS).fetchall()))
        typer.echo(f"{_many(pulls, 'pull')} in the pull log: {_status_counts(counts) or 'none yet'}.")
    if files or pulls:
        # A minute that found nothing new leaves no line in the run log.
        listed = f"{_many(files, 'new file')} listed, {_many(pulls, 'pull')} brought up to date"
        report_run(rows=files + pulls, message=listed)
    if left_out is not None:
        raise left_out


backfill_app = typer.Typer(help="Fetch what past seasons hold, long after the fact.", no_args_is_help=True)
app.add_typer(backfill_app, name="backfill")


def _hours(seconds: float) -> str:
    return _minutes(seconds) if seconds < 2 * 3600 else f"about {round(seconds / 3600):,} hours"


def _listed_days(days: Sequence[date]) -> str:
    """A few days in words, such as ``2026-11-23`` or ``2026-11-20 to 2026-11-23 (4 days)``."""
    if len(days) == 1:
        return f"{days[0]}"
    return f"{min(days)} to {max(days)} ({len(days):,} days)"


@backfill_app.command("odds")
def backfill_odds_command(
    context: typer.Context,
    seasons: Annotated[
        list[str] | None,
        typer.Option(
            "--season",
            help="A season to buy, such as 2025-26. Give it more than once for more seasons. Without it, "
            "the seasons in config/collectors.toml, or with dates, whichever saved seasons they fall in.",
        ),
    ] = None,
    first: Annotated[
        str | None, typer.Option("--from", help="The first game date to buy, such as 2026-03-14.")
    ] = None,
    last: Annotated[str | None, typer.Option("--to", help="The last game date to buy.")] = None,
    numbers: Annotated[
        list[int] | None,
        typer.Option(
            "--step", min=1, help="A step to buy, by its number. Give it more than once for more steps."
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print what there is to buy and what it costs. Buy nothing.")
    ] = False,
    spend: Annotated[bool, typer.Option("--spend", help=_SPEND_HELP)] = False,
    gap: Annotated[
        float | None,
        typer.Option(
            "--gap", min=0, max=60, help="The seconds between two calls, in place of the one in the settings."
        ),
    ] = None,
) -> None:
    """Buy past seasons' game lines and player props from The Odds API's historical endpoints.

    A past game day gets the same snapshots as a live one, and each costs ten times a live call. The
    purchase goes step by step, in the order in config/collectors.toml. What the archive already holds
    is never bought again, so the command can be stopped with Ctrl-C and run again. Run it with
    --dry-run first: that prints every step's cost and buys nothing.
    """
    from swish.collectors import odds_backfill
    from swish.collectors.odds_backfill import DayBought, DayWork, Ended, Report, Step, Where
    from swish.collectors.sources import odds, schedule

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.odds
    start = _day(first, "--from") if first is not None else None
    end = _day(last, "--to") if last is not None else None
    if start is not None and end is not None and end < start:
        raise CollectorError(f"--to {end} is before --from {start}.")

    every = odds_backfill.steps_of(rules)
    odd = [number for number in numbers or [] if number > len(every)]
    if odd:
        raise CollectorError(
            f"There is no step {odd[0]}. The steps are: "
            + ", ".join(f"{step.number} {step.name}" for step in every)
            + "."
        )
    steps = [step for step in every if numbers is None or step.number in numbers]

    if seasons is None and (start is not None or end is not None):
        schedules = [each for each in schedule.load_all(paths) if odds_backfill.game_days(each, start, end)]
        if not schedules:
            raise CollectorError(
                "No saved schedule has a game in those dates. For a past season, run "
                "`swish collect schedule --season 2025-26` with that season first."
            )
    else:
        wanted = seasons if seasons is not None else rules.backfill.seasons
        loaded = {name: schedule.load(paths, name) for name in dict.fromkeys(wanted)}
        missing = [name for name, found in loaded.items() if found is None]
        if missing:
            raise CollectorError(
                f"No schedule is saved here for {', '.join(missing)}, so its game days aren't known. Run "
                + " and ".join(f"`swish collect schedule --season {name}`" for name in missing)
                + " in this copy first. Each is one request to the NBA."
            )
        schedules = [found for found in loaded.values() if found is not None]

    if not dry_run and _odds_rules(runtime, spend) is None:
        raise CollectorError(
            "This is the dev copy, and past odds belong in the live archive: run it as "
            "`uv run swish live collect backfill odds`. To buy a day or two into the dev archive all the "
            "same, add --spend. --dry-run prints the cost and buys nothing."
        )
    pace = gap if gap is not None else rules.backfill.gap_seconds
    clock = ends_for_a_deploy(paths, new_clock())
    fetcher = _fetcher(runtime, clock, _own_gap(runtime.settings, odds.HOST, pace))
    keep = rules.backfill.keep_credits

    def days_of(works: Sequence[DayWork]) -> str:
        return _listed_days(sorted({work.day for work in works}))

    def step_line(step: Step, works: Sequence[DayWork], indent: str, name: str) -> str:
        where, to_buy, _, _ = odds_backfill.totals(works)
        calls = sum(where.values())
        most = "" if step.rule.lines else "up to "
        parts = [
            f"{where[each]:,} {each.value}" for each in Where if where[each] and each is not Where.TO_BUY
        ]
        line = f"{indent}{name:<{58 - len(indent)}} {_many(calls, 'call'):>12}"
        if where[Where.TO_BUY]:
            parts.append(f"{where[Where.TO_BUY]:,} to buy for {most}{to_buy:,} credits")
        return f"{line}: {', '.join(parts) or 'nothing to ask for'}"

    def show_survey(report: Report) -> None:
        works = report.survey
        names = [each.season for each in schedules]
        days = sorted({work.day for work in works})
        span = f", {start or days[0]} to {end or days[-1]}" if days and (start or end) else ""
        typer.echo(f"Odds backfill: {', '.join(names)}{span}. {_many(len(days), 'game day')}.")
        if report.left_to_live:
            typer.echo(
                f"  {_listed_days(report.left_to_live)} left out: not over yet, or the daily run may still "
                "buy back what they miss."
            )
        for step in steps:
            mine = [work for work in works if work.step.number == step.number]
            typer.echo(step_line(step, mine, "  ", f"{step.number}. {step.name}"))
            if len(names) > 1:
                for name in names:
                    typer.echo(
                        step_line(step, [work for work in mine if work.season == name], "       ", name)
                    )
        where, to_buy, planned, charged = odds_backfill.totals(works)
        unlisted = sum(work.unlisted for work in works if work.step.rule.lines)
        if unlisted:
            have = "it has" if unlisted == 1 else "they have"
            typer.echo(
                f"  The books never listed {_many(unlisted, 'game')}, so {have} no closing line and no props."
            )
        if planned:
            typer.echo(
                f"Bought so far: {charged:,} credits charged, of the {planned:,} those calls could have "
                f"cost ({charged / planned:.0%})."
            )
        left = report.credits
        if where[Where.TO_BUY]:
            seconds = where[Where.TO_BUY] * (pace + _ANSWER_SECONDS)
            typer.echo(
                f"To buy: {_many(where[Where.TO_BUY], 'call')} for up to {to_buy:,} credits. With {pace:g} "
                f"seconds between calls that takes {_hours(seconds)}."
            )
            waiting = [work for work in works if work.needs_lines and work.to_buy]
            if waiting:
                held, cost, _, _ = odds_backfill.totals(waiting)
                lines = next(step for step in every if step.rule.lines)
                first_then = (
                    "comes first and buys them" if lines in steps else "isn't in this run. Buy it first"
                )
                typer.echo(
                    f"  {_many(held[Where.TO_BUY], 'call')} of those, for up to {cost:,} credits, can't be "
                    f"made until their day's game lines are all in: {days_of(waiting)}. "
                    f"Step {lines.number}, {lines.name}, {first_then}."
                )
        else:
            typer.echo("Nothing is left to buy.")
        if left is not None:
            typer.echo(
                f"The Odds API says {left.remaining:,} credits remain, as of {_local(left.at)}. "
                f"{keep:,} of them are kept for the live snapshots."
            )
        else:
            typer.echo(
                "No odds call has been made from this copy yet, so the credits remaining aren't known."
            )

    progress = {"day": 0, "days": 0}

    def show_step(step: Step, days: Sequence[DayWork]) -> None:
        _, to_buy, _, _ = odds_backfill.totals(days)
        progress["day"], progress["days"] = 0, len(days)
        most = "" if step.rule.lines else "up to "
        typer.echo(f"Step {step.number}, {step.name}: {_many(len(days), 'day')}, {most}{to_buy:,} credits.")

    def show_day(bought: DayBought) -> None:
        progress["day"] += 1
        work = bought.work
        count = f"[{progress['day']:>{len(str(progress['days']))}}/{progress['days']}]"
        if work.needs_lines:
            typer.echo(f"{count} {work.day}  left for later: its game lines aren't all bought yet")
            return
        parts = [f"{bought.results[each]:,} {each.value}" for each in Where if bought.results[each]]
        line = (
            f"{count} {work.day}  {_many(sum(bought.results.values()), 'call')}: {', '.join(parts) or 'none'}"
        )
        line += f". {bought.charged:,} credits"
        if work.unlisted:
            line += f". {_many(work.unlisted, 'game')} the books never listed"
        left = odds.read_credits(paths)
        typer.echo(line + (f". {left.remaining:,} remain." if left is not None else "."))

    with _awake(not dry_run) as awake, _stoppable(paths, "bought"):
        if awake:
            typer.echo(_AWAKE_LINE)
        report = odds_backfill.run(
            paths, rules, runtime.settings.collectors.daily, fetcher, clock, schedules,
            steps=steps, first=start, last=end, dry_run=dry_run,
            on_survey=show_survey,
            on_step=show_step,
            on_day=show_day,
            on_retry=_retry_note,
        )  # fmt: skip
    if dry_run:
        typer.echo("Dry run: nothing was bought.")
        return
    _load_manifest(paths)

    results: Counter[str] = Counter()
    for bought in report.bought:
        results.update(bought.results)
    calls = sum(results.values())
    if calls:
        typer.echo(
            f"{_many(calls, 'call')}: "
            + ", ".join(f"{results[each]:,} {each.value}" for each in Where if results[each])
            + "."
        )
        line = f"Credits: {report.charged:,} charged in this run"
        if report.credits is not None:
            line += f". The Odds API says {report.credits.remaining:,} remain"
        typer.echo(line + ".")
    elif report.ended is None and not report.held_back and not report.waiting:
        typer.echo("Nothing to buy.")
    if report.waiting:
        typer.echo(
            f"No props were bought for {days_of(report.waiting)}: the game lines aren't all "
            "in. Buy the game-line step for them first."
        )
    if results[Where.TURNED_DOWN]:
        typer.echo(
            f"An answer that was turned down is kept under {paths.archive_rejected} for a look. One "
            "that was charged is not asked for again."
        )
    for step in report.held_back:
        typer.echo(
            f"Step {step.number}, {step.name}, was left out: it is bought only while at least "
            f"{step.rule.needs_credits:,} credits remain."
        )
    at = report.ended_at
    left = report.credits
    remain = f"{left.remaining:,} remain" if left is not None else "the credits remaining aren't known"
    if report.ended is Ended.FAILED and at is not None:
        typer.echo(
            f"Stopped at {at.day}: {report.problem}. What was bought is saved. Run the same command "
            "again to carry on.",
            err=True,
        )
    elif report.ended is Ended.TURNED_DOWN and at is not None:
        typer.echo(
            f"Stopped at {at.day}: three answers in a row failed their check ({report.problem}). Look at "
            "them before running this again.",
            err=True,
        )
    elif report.ended is Ended.STEP_NOT_COVERED and at is not None:
        stage, rest = ("partway through", "the rest of it") if report.partway else ("before", "the step")
        typer.echo(
            f"Stopped {stage} step {at.step.number}, {at.step.name}: {remain}, and {rest} would leave "
            f"fewer than the {keep:,} kept for the live snapshots. To buy part of it, name a season or "
            "dates.",
            err=True,
        )
    elif report.ended is Ended.DAY_NOT_COVERED and at is not None:
        stage, rest = ("partway through", "the rest of it") if report.partway else ("before", "the day")
        typer.echo(
            f"Stopped {stage} {at.day}: {remain}, and {rest} would leave fewer than the {keep:,} kept "
            "for the live snapshots.",
            err=True,
        )
    words = [f"{results[each]:,} {each.value}" for each in Where if results[each]]
    if report.charged:
        words.append(f"{report.charged:,} credits")
    report_run(rows=results[Where.SAVED], message=", ".join(words) or "nothing to buy")
    if report.ended is not None:
        raise typer.Exit(1)


def _seasons_from(first: str, today: date) -> list[str]:
    """Every season from ``first`` to the one ``today`` falls in, such as 2021-22 to 2026-27."""
    from swish.collectors.sources import schedule

    last = int(schedule.season_of(today, [])[:4])
    return [f"{year}-{(year + 1) % 100:02d}" for year in range(int(first[:4]), last + 1)]


@backfill_app.command("injuries")
def backfill_injuries_command(
    context: typer.Context,
    seasons: Annotated[
        list[str] | None,
        typer.Option(
            "--season",
            help="A season to fetch, such as 2023-24. Give it more than once for more seasons. Without "
            "it, every season from the one in config/collectors.toml on, or with dates, whichever "
            "saved seasons they fall in.",
        ),
    ] = None,
    first: Annotated[
        str | None, typer.Option("--from", help="The first day to fetch, such as 2024-03-14.")
    ] = None,
    last: Annotated[str | None, typer.Option("--to", help="The last day to fetch.")] = None,
    recheck: Annotated[
        bool,
        typer.Option(
            "--recheck-not-there",
            help="Ask again for the reports an earlier run wrote down as not there, too. For reports that "
            "were turned away while the NBA was refusing this computer.",
        ),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print what there is to fetch. Fetch nothing.")
    ] = False,
    gap: Annotated[
        float | None,
        typer.Option(
            "--gap", min=0, max=600, help="The seconds between two requests, in place of the host's own."
        ),
    ] = None,
) -> None:
    """Fetch past seasons' injury reports, which the NBA still serves.

    A past day gets the reports a live day gets: the ones between the two times of day in
    config/collectors.toml, one an hour until December 22, 2025 and one every 15 minutes since. What
    the archive already holds is never fetched again, so the command can be stopped with Ctrl-C and
    run again. Run it with --dry-run first.
    """
    from swish.collectors import injury_backfill
    from swish.collectors.injury_backfill import DayFetched, Ended, Report, Where
    from swish.collectors.sources import nba, schedule

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.timed
    start = _day(first, "--from") if first is not None else None
    end = _day(last, "--to") if last is not None else None
    if start is not None and end is not None and end < start:
        raise CollectorError(f"--to {end} is before --from {start}.")
    clock = ends_for_a_deploy(paths, new_clock())

    if seasons is None and (start is not None or end is not None):
        schedules = [
            each for each in schedule.load_all(paths) if injury_backfill.season_days(each, start, end)
        ]
        if not schedules:
            raise CollectorError(
                "No saved schedule covers those dates. For a past season, run "
                "`swish collect schedule --season 2023-24` with that season first."
            )
    else:
        today = clock.now().astimezone(EASTERN).date()
        wanted = seasons if seasons is not None else _seasons_from(rules.injury_history_from, today)
        loaded = {name: schedule.load(paths, name) for name in dict.fromkeys(wanted)}
        missing = [name for name, found in loaded.items() if found is None]
        if missing:
            raise CollectorError(
                f"No schedule is saved here for {', '.join(missing)}, so its days aren't known. Run "
                + " and ".join(f"`swish collect schedule --season {name}`" for name in missing)
                + " in this copy first. Each is one request to the NBA."
            )
        schedules = [found for found in loaded.values() if found is not None]

    own = _own_gap(runtime.settings, nba.INJURY_HOST, gap)
    pace = own.gap(nba.INJURY_HOST)
    fetcher = _fetcher(runtime, clock, own)

    def where_words(where: Counter[str]) -> str:
        return ", ".join(f"{where[each]:,} {each.value}" for each in Where if where[each]) or "none"

    progress = {"day": 0, "days": 0}

    def show_survey(report: Report) -> None:
        works = report.survey
        names = [each.season for each in schedules]
        span = names[0] if len(names) == 1 else f"{names[0]} to {names[-1]}"
        typer.echo(
            f"Injury report backfill: {span}, the reports from {rules.injury_from} to {rules.injury_to} "
            f"Eastern. {_many(len(works), 'day')}."
        )
        for name in names:
            mine = [work for work in works if work.season == name]
            where = injury_backfill.totals(mine)
            typer.echo(
                f"  {name}  {_many(len(mine), 'day'):>9}  {_many(sum(where.values()), 'report'):>14}: "
                f"{where_words(where)}"
            )
        if report.left_to_live:
            typer.echo(f"  {_listed_days(report.left_to_live)} left out: collected live, or not over yet.")
        to_fetch = injury_backfill.totals(works)[Where.TO_FETCH]
        progress["days"] = sum(1 for work in works if work.to_fetch)
        if to_fetch:
            size = to_fetch * injury_backfill.REPORT_BYTES
            weight = f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(round(size / 1e6), 1):,} MB"
            typer.echo(
                f"To fetch: {_many(to_fetch, 'report')}, about {weight} if each is there. With {pace:g} "
                f"seconds between requests that takes {_hours(to_fetch * (pace + _ANSWER_SECONDS))}."
            )
        else:
            typer.echo("Nothing is left to fetch.")

    def show_day(fetched: DayFetched) -> None:
        progress["day"] += 1
        count = f"[{progress['day']:>{len(str(progress['days']))}}/{progress['days']}]"
        parts = [f"{number:,} {word}" for word, number in fetched.results.items() if number]
        line = f"{count} {fetched.work.day}  {_many(sum(fetched.results.values()), 'report')}: "
        line += ", ".join(parts) or "none"
        if fetched.unchecked:
            line += ". With no saved report to check the host by, those not there are asked for next time"
        typer.echo(line + ".")

    with _awake(not dry_run) as awake, _stoppable(paths, "fetched"):
        if awake:
            typer.echo(_AWAKE_LINE)
        report = injury_backfill.run(
            paths, rules, runtime.settings.collectors.daily, fetcher, clock, schedules,
            first=start, last=end, dry_run=dry_run, recheck=recheck, on_survey=show_survey, on_day=show_day,
        )  # fmt: skip
    if dry_run:
        typer.echo("Dry run: nothing was fetched.")
        return
    _load_manifest(paths)

    results: Counter[str] = Counter()
    for fetched in report.fetched:
        results.update(fetched.results)
    words = [f"{number:,} {word}" for word, number in results.items() if number]
    if results:
        typer.echo(f"{_many(sum(results.values()), 'report')}: {', '.join(words)}.")
    elif report.ended is None:
        typer.echo("Nothing to fetch.")
    if results["turned down"]:
        typer.echo(f"An answer that was turned down is kept under {paths.archive_rejected} for a look.")
    if report.ended is Ended.FAILED:
        typer.echo(
            f"Stopped at {report.ended_at}: five requests in a row got no usable answer "
            f"({report.problem}). What was fetched is saved. Run the same command again to carry on.",
            err=True,
        )
    elif report.ended is Ended.TURNED_DOWN:
        typer.echo(
            f"Stopped at {report.ended_at}: three answers in a row weren't reports ({report.problem}). "
            "Look at them before running this again.",
            err=True,
        )
    elif report.ended is Ended.REFUSED:
        typer.echo(
            f"Stopped at {report.ended_at}: {report.problem}. Nothing of that day was written down as "
            "not there. Wait a while, then run the same command again, with a longer --gap.",
            err=True,
        )
    report_run(rows=results[Where.SAVED], message=", ".join(words) or "nothing to fetch")
    if report.ended is not None:
        raise typer.Exit(1)


@backfill_app.command("reference")
def backfill_reference_command(
    context: typer.Context,
    seasons: Annotated[
        list[str] | None,
        typer.Option(
            "--season",
            help="A season to fetch, such as 2023-24. Give it more than once for more seasons. Without "
            "it, every season from the ones in config/collectors.toml on.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print what there is to fetch. Fetch nothing.")
    ] = False,
    gap: Annotated[
        float | None,
        typer.Option(
            "--gap",
            min=0,
            max=600,
            help="Wait at least this many seconds between two requests, for this run only.",
        ),
    ] = None,
) -> None:
    """Fetch past seasons' reference data: team rosters, season totals, the draft combine, the draft
    history and the list of every player.

    The rosters and the season totals are fetched for every finished season from the first one in
    config/collectors.toml, and the combine from its own first season. Once all of those are saved,
    the same run asks for the details of each player who played and is on no saved roster, one call
    each. What the archive already holds is never fetched again, so the command can be stopped with
    Ctrl-C and run again. Run it with --dry-run first.

    The current season's rosters are not fetched here: `swish collect daily` polls them every morning.
    """
    from swish.collectors import reference_backfill
    from swish.collectors.reference_backfill import Report, Where
    from swish.collectors.sources import nba, reference, schedule

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.reference
    clock = ends_for_a_deploy(paths, new_clock())
    today = clock.now().astimezone(EASTERN).date()
    current = schedule.season_of(today, schedule.load_all(paths))
    begins = min(rules.history_from, rules.combine_from)
    covered = reference.seasons_between(begins, current)
    if not covered:
        raise CollectorError(
            f"The backfill covers no season yet: config/collectors.toml has it begin with {begins}, and "
            f"the season now is {current}."
        )
    for name in seasons or []:
        if name not in covered:
            raise CollectorError(
                f'"{name}" is not a season the backfill covers. It fetches {covered[0]} to {covered[-1]}.'
            )
    pace = _paced(runtime.settings, [nba.STATS_HOST], gap)
    fetcher = _fetcher(runtime, clock, pace)

    def where_words(where: Counter[Where]) -> str:
        return ", ".join(f"{where[each]:,} {each.value}" for each in Where if where[each])

    def kind_lines(asks: Sequence[reference_backfill.Ask]) -> None:
        counts = reference_backfill.totals(asks)
        for endpoint, name in reference.NAMES.items():
            if endpoint in counts:
                typer.echo(
                    f"  {name:<15} {sum(counts[endpoint].values()):>5,}: {where_words(counts[endpoint])}"
                )

    def to_fetch_line(asks: Sequence[reference_backfill.Ask]) -> None:
        count = sum(1 for ask in asks if ask.where is Where.TO_FETCH)
        if count:
            seconds = count * (pace.gap(nba.STATS_HOST) + _ANSWER_SECONDS)
            typer.echo(
                f"To fetch: {_many(count, 'file')} from {nba.STATS_HOST}. That takes {_minutes(seconds)}."
            )

    # A line is printed for each group of files once the last of them has ended: a season's rosters,
    # or every file of another kind.
    waiting: Counter[str] = Counter()
    ended: dict[str, list[tuple[PlannedPull, Outcome]]] = {}
    shown = 0

    def group(pull: PlannedPull) -> str:
        name = reference.NAMES[pull.endpoint]
        return f"{pull.season} {name}" if pull.endpoint == reference.ROSTER else name

    def count_groups(asks: Sequence[reference_backfill.Ask]) -> None:
        waiting.update(group(ask.pull) for ask in asks if ask.where is Where.TO_FETCH)

    def show_survey(report: Report) -> None:
        finished = reference.seasons_between(rules.history_from, reference.before(report.current))
        whole = f"{finished[0]} to {finished[-1]}" if finished else "no finished season"
        which = f"{', '.join(seasons)} only" if seasons else whole
        typer.echo(
            f"Reference backfill: {which}. Rosters and season totals go back to {rules.history_from}, "
            f"the draft combine to {rules.combine_from}."
        )
        kind_lines(report.files)
        if report.details is not None:
            kind_lines(report.details)
            if not report.details:
                typer.echo("  Every player who played is on a saved roster, so no player details are needed.")
        elif seasons:
            typer.echo("  Player details are left to a run of every season.")
        else:
            typer.echo(
                "  Player details, for those who played and are on no roster, are counted once every "
                "roster and season's totals are saved, and fetched by the same run."
            )
        to_fetch_line(report.to_fetch)
        if not report.to_fetch:
            typer.echo("Nothing is left to fetch.")
        count_groups(report.to_fetch)

    def show_details(report: Report) -> None:
        asks = report.details or []
        typer.echo("Every roster and season's totals is saved. Players who played and are on no roster:")
        kind_lines(asks)
        if not asks:
            typer.echo("  none, so no player details are needed.")
        to_fetch_line(asks)
        count_groups(asks)

    def show(pull: PlannedPull, outcome: Outcome) -> None:
        nonlocal shown
        name = group(pull)
        ended.setdefault(name, []).append((pull, outcome))
        if len(ended[name]) < waiting[name]:
            return
        shown += 1
        counts = Counter(each.result for _, each in ended[name])
        if counts[Result.STOPPED] == len(ended[name]):
            return
        parts = [f"{counts[result]:,} {word}" for result, word in _WORDS.items() if counts[result]]
        typer.echo(f"[{shown:>{len(str(len(waiting)))}}/{len(waiting)}] {name}: {', '.join(parts)}")
        for each_pull, each in ended[name]:
            if each.result in (Result.REJECTED, Result.FAILED):
                typer.echo(f"      {reference.what(each_pull)}: {each.detail}")

    with _awake(not dry_run) as awake, _stoppable(paths, "fetched"):
        if awake:
            typer.echo(_AWAKE_LINE)
        report = reference_backfill.run(
            paths, rules, fetcher, clock, current, only=seasons, dry_run=dry_run,
            on_survey=show_survey, on_details=show_details, on_end=show, on_retry=_retry_note,
        )  # fmt: skip
    if dry_run:
        typer.echo("Dry run: nothing was fetched.")
        return
    _load_manifest(paths)

    counts = Counter(outcome.result for _, outcome in report.ended)
    words = [f"{counts[result]:,} {word}" for result, word in _WORDS.items() if counts[result]]
    if report.ended:
        typer.echo(f"{_many(len(report.ended), 'file')}: {', '.join(words)}.")
    if counts[Result.REJECTED]:
        typer.echo(
            f"A file that was turned down is kept under {paths.archive_rejected} for a look, and is "
            "asked for again by the next run."
        )
    for note in _stop_notes(fetcher.stopped()):
        typer.echo(note, err=True)
    left = len(report.ended) - counts[Result.SAVED]
    if left and not fetcher.stopped():
        typer.echo("Run the same command again to fetch what is missing.")
    report_run(rows=counts[Result.SAVED], message=", ".join(words) or "nothing to fetch")
    if counts[Result.FAILED] or counts[Result.STOPPED]:
        raise typer.Exit(1)
