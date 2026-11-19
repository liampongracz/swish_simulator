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
from swish.collectors.plans import PlannedPull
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


def _fetcher(runtime: Runtime, clock: Clock | None = None) -> Fetcher:
    clock = clock or new_clock()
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


def _estimate(runtime: Runtime, hosts: Counter[str]) -> str:
    """How many requests go to each host, and how long they take at each host's pace."""
    seconds = 0.0
    for name, count in hosts.items():
        rule = runtime.settings.collectors.hosts[name]
        seconds += count * ((rule.min_gap_seconds + rule.max_gap_seconds) / 2 + _ANSWER_SECONDS)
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
    if jobs:
        typer.echo(f"  {_estimate(runtime, Counter(job.request.host for job in jobs))}")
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


_STATUS_ORDER = ("done", "unchanged", "pending", "failed", "unavailable", "missed")


def _status_counts(statuses: Counter[str]) -> str:
    return ", ".join(f"{statuses[status]:,} {status}" for status in _STATUS_ORDER if statuses[status])


def _what(pull: PlannedPull) -> str:
    """A planned pull in a few words, such as ``OKC at POR 2026-11-10 boxscorematchupsv3 (second pull)``."""
    if pull.game_id is None or pull.label is None:
        return f"{pull.source}/{pull.endpoint}"
    teams = pull.label.split("_")[0].replace("-at-", " at ")
    return f"{teams} {pull.game_date} {pull.endpoint}{' (second pull)' if pull.reason == 'repull' else ''}"


def _load_logs(runtime: Runtime, clock: Clock, days: list[date] | None = None) -> None:
    """Bring the manifest and the pull log up to date. The files are safe whether or not this works."""
    from swish.collectors import pull_log

    try:
        load_pending(runtime.paths)
        pull_log.load(runtime.paths, runtime.settings.collectors.daily, clock.now(), days)
    except SwishError as error:
        typer.echo(
            f"The files and plans are saved, and the database's logs are still to load: {error} "
            "Then run `swish collect load-logs`."
        )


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
) -> None:
    """The daily run: the schedule, last night's games, second pulls, and whatever an earlier day owes.

    It plans each day from the first one that isn't complete up to today and fetches what is due and
    not done. After a gap it catches up in date order. Running it twice costs one schedule request.
    """
    from swish.collectors import daily, planner, plans
    from swish.collectors.daily import RunReport
    from swish.collectors.sources import games

    runtime: Runtime = context.obj
    paths = runtime.paths
    rules = runtime.settings.collectors.daily
    clock = new_clock()
    fetcher = _fetcher(runtime, clock)
    start = _day(first, "--from") if first is not None else None

    earlier = [day for day in plans.days(paths) if day < planner.collecting_day(clock.now(), rules)]
    names = {(file.source, file.endpoint): file.name for file in games.FILES}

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
            standing = Counter(each.status.value for each in work.before.values())
            typer.echo(
                f"  {work.day}  {_many(len(work.plan.pulls), 'pull'):>10}: {_status_counts(standing)}. "
                f"{len(work.to_fetch):,} to fetch."
            )
            for label, reason in (("last night's games", "scheduled"), ("second pulls", "repull")):
                played: dict[date, set[str]] = {}
                for pull in work.plan.pulls:
                    if pull.game_id is not None and pull.game_date is not None and pull.reason == reason:
                        played.setdefault(pull.game_date, set()).add(pull.game_id)
                for game_day, game_ids in sorted(played.items()):
                    these = [
                        pull
                        for pull in work.plan.pulls
                        if (pull.game_date, pull.reason) == (game_day, reason)
                    ]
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
            hosts.update(_host_of(pull) for pull in work.to_fetch)
        if hosts:
            typer.echo(f"{_many(sum(hosts.values()), 'pull')} to fetch: {_estimate(runtime, hosts)}")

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
            if outcome.result in (Result.REJECTED, Result.FAILED):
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
        typer.echo(
            f"[{shown:>{len(str(total))}}/{total}] {pull.game_date} {away:>3} at {home:<3}  "
            f"{', '.join(parts)}{second}"
        )
        for each_pull, each in ended[key]:
            if each.result in (Result.REJECTED, Result.FAILED):
                typer.echo(f"      {names[each_pull.source, each_pull.endpoint]}: {each.detail}")

    report = daily.run(
        paths, rules, fetcher, clock, start=start, dry_run=dry_run, report=show, on_retry=_retry_note,
        on_plan=count_games,
    )  # fmt: skip
    if dry_run:
        typer.echo("Dry run: nothing was fetched and no plan was written.")
        return

    counts = Counter(outcome.result for outcome in report.outcomes)
    if report.outcomes:
        typer.echo(
            f"{_many(len(report.outcomes), 'pull')}: "
            + ", ".join(f"{counts[result]:,} {word}" for result, word in _WORDS.items())
            + "."
        )
    else:
        typer.echo("Nothing to fetch.")
    for work in report.days:
        after = Counter(each.status.value for each in report.after[work.day].values())
        if work.day in report.complete:
            state = "complete"
        elif all(each.status.final for each in report.after[work.day].values()):
            state = "not settled, so a later run may add pulls"
        else:
            state = "still open"
        typer.echo(f"  {work.day}  {state}: {_status_counts(after)}")
    _load_logs(runtime, clock, [work.day for work in report.days])
    for note in _stop_notes(fetcher.stopped()):
        typer.echo(note, err=True)
    schedule_failed = report.schedule is not None and not report.schedule.done
    if schedule_failed or counts[Result.FAILED] or counts[Result.STOPPED]:
        raise typer.Exit(1)


def _host_of(pull: PlannedPull) -> str:
    from swish.collectors.sources import nba

    return nba.LIVE_HOST if pull.source == nba.LIVE_SOURCE else nba.STATS_HOST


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
    counts = Counter(each.status.value for each in standings.values())
    state = "complete" if plan.settled and all(each.status.final for each in standings.values()) else "open"
    if not plan.settled:
        state = "not settled: a later run may add pulls"
    typer.echo(f"  {_many(len(plan.pulls), 'pull')}: {_status_counts(counts)}. The day is {state}.")
    for pull in plan.pulls:
        standing = standings[pull.key]
        if standing.status.final and standing.status.value in ("done", "unchanged") and not everything:
            continue
        line = f"  {pull.pull_id:>7}  {standing.status.value:<11}  {_what(pull)}"
        if standing.attempts:
            line += f"  {_many(standing.attempts, 'try', 'tries')}"
        if standing.last_error:
            line += f": {standing.last_error}"
        if standing.next_try_at is not None and standing.next_try_at > now:
            line += f". Next try {_local(standing.next_try_at)}"
        typer.echo(line)


@app.command("load-logs")
def load_logs_command(context: typer.Context) -> None:
    """Bring the database's two logs up to date: the list of archive files and the pull log.

    The collectors write files, never the database, so this is what makes their work show up there.
    Safe to run at any time. `swish collect daily` runs it when it finishes.
    """
    from swish.collectors import pull_log, queries
    from swish.db import visit

    runtime: Runtime = context.obj
    files = load_pending(runtime.paths)
    pulls = pull_log.load(runtime.paths, runtime.settings.collectors.daily, new_clock().now())
    typer.echo(f"{_many(files, 'new file')} added to the list of archive files.")
    with visit(runtime.paths) as db:
        counts = Counter(dict(db.execute(queries.COUNT_PULLS_BY_STATUS).fetchall()))
    typer.echo(f"{_many(pulls, 'pull')} in the pull log: {_status_counts(counts) or 'none yet'}.")
