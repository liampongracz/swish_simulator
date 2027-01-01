"""The scheduler's commands: the lanes cron starts, the commands for a person, and ``swish deploy``."""

from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, cast

import typer

from swish.common import EASTERN, LANES, Clock, Lane, Runtime, SystemClock, cron, report_run
from swish.common.doctor import Status, check_cron, check_wake
from swish.scheduler import (
    alerts,
    awake,
    backup,
    health,
    job_runs,
    lanes,
    morning,
    phone,
    projection_runs,
    pulse,
    refit,
    request_runs,
    status,
    tidy,
    watch,
)
from swish.scheduler import deploy as deploying
from swish.scheduler.run_log import Run
from swish.scheduler.web import Web, new_web

# A restore whose archive didn't come back has a problem for each file. This many are named.
MOST_PROBLEMS = 20


def new_clock() -> Clock:
    """The clock the lanes read. A test puts its own in its place."""
    return SystemClock()


def web() -> Web:
    """The web the alert commands reach Pushover and healthchecks.io through. A test puts its own in
    its place."""
    return new_web()


def _lane_names(runtime: Runtime, names: list[str] | None, default: tuple[Lane, ...]) -> list[Lane]:
    for name in names or []:
        if name not in runtime.settings.jobs.lanes:
            typer.echo(f"There is no lane called {name}. The lanes are {', '.join(LANES)}.", err=True)
            raise typer.Exit(2)
    return [cast(Lane, name) for name in names] if names else list(default)


def _day(text: str) -> date:
    """A day that was typed, as every command takes one."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise lanes.SchedulerError(
            f'"{text}" isn\'t a day swish can read. Write it like 2026-12-08.'
        ) from None


def _run_summary(run: Run) -> str:
    target = f" for {run.target.isoformat()}" if run.target is not None else ""
    more = f": {run.message}" if run.message else ""
    return f"{run.job_name}{target}: {run.status}{more}"


def lane(
    context: typer.Context,
    name: Annotated[str, typer.Argument(help="fetch, react, run or bulk.")],
) -> None:
    """One start of a lane. Cron runs this every minute for each of the four lanes.

    The lane works out which of its jobs are due and not done, runs them and ends. If the lane is
    already working, or is paused, it ends at once.
    """
    runtime: Runtime = context.obj
    (chosen,) = _lane_names(runtime, [name], ())
    report = lanes.run_lane(runtime, new_clock(), chosen)
    for run in report.runs:
        typer.echo(_run_summary(run))


def run(
    context: typer.Context,
    job: Annotated[str, typer.Argument(help="A job in config/jobs.toml, such as load_run_log.")],
    day: Annotated[
        datetime | None,
        typer.Option(
            "--date", formats=["%Y-%m-%d"], help="The day to run a daily job for. Today if left out."
        ),
    ] = None,
) -> None:
    """Start one job now, under its lane's lock, so it can't collide with the timed one.

    The job runs whatever the run log says about it, and its run is logged as started by hand. If its
    lane is working, the command waits for it.
    """
    runtime: Runtime = context.obj
    done = lanes.run_by_hand(
        runtime, new_clock(), job, day.date() if day is not None else None, say=typer.echo
    )
    typer.echo(_run_summary(done))
    file = lanes.log_file(runtime.paths, done)
    if file is not None:
        typer.echo(f"Its log is {file}")
    if not done.done:
        raise typer.Exit(1)


def pause(
    context: typer.Context,
    names: Annotated[
        list[str] | None,
        typer.Argument(help="The lanes to pause. Left out: react, run and bulk, and not fetch."),
    ] = None,
    every: Annotated[bool, typer.Option("--all", help="Pause all four lanes, fetch among them.")] = False,
) -> None:
    """Pause the lanes for maintenance. A job that is running is left to finish.

    The fetch lane keeps going unless it is named or ``--all`` is given, because its pulls can't be
    made again later. `swish resume` undoes this.
    """
    runtime: Runtime = context.obj
    default = LANES if every else tuple(name for name in LANES if name != "fetch")
    now = new_clock().now()
    for name in _lane_names(runtime, names, default):
        fresh = lanes.pause(runtime.paths, name, now, "Run `swish resume` to let it work again.")
        typer.echo(f"{name}: paused" if fresh else f"{name}: was paused already")
    if not names and not every:
        typer.echo("fetch: left running, so no timed pull is missed")


def resume(
    context: typer.Context,
    names: Annotated[
        list[str] | None, typer.Argument(help="The lanes to resume. Left out: all four.")
    ] = None,
) -> None:
    """Let paused lanes work again. Each one picks up what is due at its next start."""
    runtime: Runtime = context.obj
    for name in _lane_names(runtime, names, LANES):
        was = lanes.resume(runtime.paths, name)
        typer.echo(f"{name}: resumed" if was else f"{name}: wasn't paused")


def show_status(context: typer.Context) -> None:
    """Show when each lane last started, what ran today and which daily jobs are not done."""
    runtime: Runtime = context.obj
    for line in status.lines(runtime, new_clock().now()):
        typer.echo(line)


def keep_awake(context: typer.Context) -> None:
    """Hold the laptop awake for the next two minutes if there is a reason to: it has just woken for
    the morning, or today has games still to tip. The fetch lane runs this every minute."""
    runtime: Runtime = context.obj
    reason = awake.reason_to_hold(runtime, new_clock().now())
    if reason is None:
        typer.echo("The laptop is free to sleep: there is nothing to stay awake for.")
    elif awake.hold():
        typer.echo(f"Holding the laptop awake, because {reason}.")
    else:
        typer.echo(f"The laptop should stay awake, because {reason}. This computer has no caffeinate.")


def live(context: typer.Context) -> None:
    """Run a swish command in the live copy: `swish live status`, `swish live pause`, and so on.

    It starts the live copy's own swish with SWISH_ENV=live, as cron does, so nothing in the working
    clone's code runs against the live data.
    """
    runtime: Runtime = context.obj
    program = runtime.paths.live_copy / ".venv" / "bin" / "swish"
    if not program.is_file():
        typer.echo(f"There is no live copy with an environment at {runtime.paths.live_copy}.", err=True)
        raise typer.Exit(1)
    if not context.args:
        typer.echo("Say which command to run there, such as `swish live status`.", err=True)
        raise typer.Exit(2)
    env = deploying.clean_environment(runtime.paths, SWISH_ENV="live")
    done = deploying.run_command(
        [str(program), *context.args], cwd=runtime.paths.live_copy, env=env, show=True
    )
    raise typer.Exit(done.code)


cron_app = typer.Typer(
    help="The crontab lines that start the four lanes from the live copy every minute.",
    no_args_is_help=True,
)


def _live_ready(runtime: Runtime) -> None:
    program = runtime.paths.live_copy / ".venv" / "bin" / "swish"
    if not program.is_file():
        typer.echo(
            f"There is no live copy with an environment at {runtime.paths.live_copy}, so cron would "
            "have nothing to start. Run `uv run swish deploy` first.",
            err=True,
        )
        raise typer.Exit(1)


def _crontab() -> str:
    crontab = cron.read_crontab()
    if crontab is None:
        typer.echo("This computer has no crontab tool, so there is nothing to install into.", err=True)
        raise typer.Exit(1)
    return crontab


@cron_app.command("show")
def cron_show(context: typer.Context) -> None:
    """Print the lines, and say whether the crontab has them and whether the wake time is set."""
    runtime: Runtime = context.obj
    typer.echo(cron.block(runtime.paths))
    typer.echo("")
    crontab = cron.read_crontab()
    wake_at = runtime.settings.jobs.laptop.wake_at
    for check in (check_cron(runtime.paths, crontab), check_wake(wake_at, cron.read_wake_schedule())):
        if check is not None:
            typer.echo(f"{check.name}: {check.detail}.")
    if crontab is None:
        typer.echo("This computer has no crontab tool, so the lines can't be installed here.")


@cron_app.command("install")
def cron_install(
    context: typer.Context,
    yes: Annotated[bool, typer.Option("--yes", help="Don't ask before changing the crontab.")] = False,
) -> None:
    """Put the four lines in this user's crontab, or bring them up to date. Other lines are kept.

    From the next minute, cron starts the lanes from the live copy and they run whatever is due.
    """
    runtime: Runtime = context.obj
    _live_ready(runtime)
    crontab = _crontab()
    if not cron.missing_lanes(crontab, runtime.paths):
        typer.echo("The crontab already has the four lines. Nothing to do.")
        return
    changed = cron.with_block(crontab, runtime.paths)
    typer.echo("These lines go into your crontab:\n")
    typer.echo(cron.block(runtime.paths))
    typer.echo("\nFrom the next minute cron starts the four lanes from the live copy.")
    if not yes and not typer.confirm("Change the crontab?"):
        typer.echo("Nothing was changed.")
        raise typer.Exit(1)
    cron.write_crontab(changed)
    typer.echo("Done. `uv run swish live status` shows the lanes starting.")
    typer.echo("To stop them: `uv run swish live pause --all`, or `uv run swish cron remove`.")
    wake = check_wake(runtime.settings.jobs.laptop.wake_at, cron.read_wake_schedule())
    if wake is not None and wake.status is not Status.OK:
        typer.echo(f"One thing is left, which needs your password: {wake.detail}.")


@cron_app.command("remove")
def cron_remove(context: typer.Context) -> None:
    """Take the four lines out of the crontab. Other lines are kept. Nothing then runs by itself."""
    crontab = _crontab()
    rest = cron.without_block(crontab)
    if rest == crontab.strip("\n"):
        typer.echo("The crontab has no swish lines. Nothing to do.")
        return
    cron.write_crontab(f"{rest}\n" if rest else "")
    typer.echo("The lines are out of the crontab. A lane that is working now finishes its job.")


def watch_command(context: typer.Context) -> None:
    """Look for problems, open and close alerts, and send to the phone what is due to go. The react
    lane runs this every minute."""
    runtime: Runtime = context.obj
    now = new_clock().now()
    rules = runtime.settings.jobs.alerts
    went = failed = 0
    why: str | None = None
    with alerts.changing(runtime.paths) as book:
        before = {alert.alert_id for alert in book.open_alerts()}
        found, checked, broke = watch.look(runtime, now, book)
        alerts.record(book, found, checked, now)
        after = {alert.alert_id for alert in book.open_alerts()}
        # Without Pushover nothing can go. The alerts stay unsent, and go once it is set up.
        if phone.set_up(runtime):
            for message in alerts.to_send(book, now, rules):
                # Saved before each message, with what the one before it came to. On a disk so full that
                # this can't be written, nothing would remember that the message went, and every minute
                # would send it again, so none is sent.
                alerts.save(runtime.paths, book)
                delivery = phone.send(runtime, message, now, web())
                went += delivery.delivered
                failed += not delivery.delivered
                typer.echo(f"{'Sent' if delivery.delivered else 'Not sent'}: {message.title}")
                if delivery.why:
                    typer.echo(f"  {delivery.why}")
                if delivery.delivered:
                    alerts.sent(book, message, now)
                else:
                    # The rest would fail the same way, so they wait with this one.
                    alerts.not_sent(book, now, delivery.try_again)
                    why = delivery.why
                    break
    opened, closed = len(after - before), len(before - after)
    for line in broke:
        typer.echo(line, err=True)
    typer.echo(f"{opened} opened, {closed} closed, {went} sent to the phone, {len(after)} open.")
    alerts.load(runtime.paths)
    if opened or closed or went or failed or broke:
        words = [f"{opened} opened", f"{closed} closed", f"{went} sent"]
        if failed:
            words.append(f"{failed} not sent: {why}")
        report_run(rows=opened + closed, message=", ".join(words))
    if broke:
        raise typer.Exit(1)


def morning_message(
    context: typer.Context,
    day: Annotated[
        str | None, typer.Argument(help="The day the message is for. A day that has passed is not sent.")
    ] = None,
) -> None:
    """Send the morning message to the phone: every problem that is open and each item of the health
    summary that isn't ok, or one line saying that all is well."""
    runtime: Runtime = context.obj
    now = new_clock().now()
    today = now.astimezone(EASTERN).date()
    if day is not None and _day(day) != today:
        typer.echo(f"The morning message for {day} is not sent late.")
        report_run(message="not sent: its day has passed")
        return
    with alerts.changing(runtime.paths) as book:
        message = morning.build(runtime, book, now)
        typer.echo(message.text)
        # Not sent where it can't be written down that it was, as in the watch job.
        alerts.save(runtime.paths, book)
        delivery = phone.send(runtime, message, now, web())
        if delivery.delivered:
            alerts.sent(book, message, now, counts=False)
        if delivery.delivered or not delivery.try_again:
            book.morning_message_for = today
    if delivery.delivered:
        report_run(rows=1, message="sent")
    elif not delivery.try_again:
        typer.echo(f"Not sent: {delivery.why}.")
        report_run(message=f"not sent: {delivery.why}", partial=True)
    else:
        typer.echo(f"Not sent: {delivery.why}.", err=True)
        raise typer.Exit(1)


def health_command(
    context: typer.Context,
    day: Annotated[str | None, typer.Argument(help="The day to sum up. Left out: today.")] = None,
) -> None:
    """Work out the day's health summary, keep it and print it. The morning chain's check step."""
    runtime: Runtime = context.obj
    now = new_clock().now()
    target = _day(day) if day is not None else now.astimezone(EASTERN).date()
    items = health.summarize(runtime, target, now)
    health.write(runtime.paths, target, items, now)
    typer.echo(f"Health summary for {target}")
    for item in items:
        typer.echo(health.line(item))
    counts = Counter(item.status for item in items)
    report_run(
        rows=len(items),
        message=", ".join(f"{counts[each]} {each}" for each in ("ok", "warn", "fail") if counts[each]),
    )
    health.load(runtime.paths, target, items, now)


def pulse_command(context: typer.Context) -> None:
    """Send the game-day signal to healthchecks.io if one is due, and pause its check after the last
    tip. The fetch lane runs this every minute. It fails when either couldn't be done, so that the run log
    says so, and the watch job once it has gone on for a while."""
    runtime: Runtime = context.obj
    did = pulse.game_day_pulse(runtime, new_clock().now(), web())
    typer.echo(did or "No signal is due.")


def signal(
    context: typer.Context,
    which: Annotated[str, typer.Argument(help="morning-chain, the only signal sent by a job.")],
) -> None:
    """Tell healthchecks.io that the morning chain finished. The chain's last step."""
    runtime: Runtime = context.obj
    if which != "morning-chain":
        typer.echo(f"There is no signal called {which}. The one there is: morning-chain.", err=True)
        raise typer.Exit(2)
    failed = pulse.morning_chain_signal(runtime, new_clock().now(), web())
    if failed is None:
        typer.echo("Sent the morning chain's signal.")
        report_run(message="sent")
    elif failed == pulse.NOT_SET_UP:
        typer.echo(f"Not sent: {failed}.")
        report_run(message=f"not sent: {failed}", partial=True)
    else:
        typer.echo(f"Not sent: {failed}.", err=True)
        raise typer.Exit(1)


def show_alerts(
    context: typer.Context,
    test: Annotated[
        bool,
        typer.Option("--test", help="Send a test message to the phone and a signal to each check."),
    ] = False,
) -> None:
    """List the problems that are open. With --test, try Pushover and healthchecks.io."""
    runtime: Runtime = context.obj
    now = new_clock().now()
    if test:
        message = alerts.Message(
            "swish: test", "This is a test message from swish. Alerts will look like this."
        )
        delivery = phone.send(runtime, message, now, web())
        if phone.set_up(runtime):
            typer.echo("Pushover: sent." if delivery.delivered else f"Pushover: not sent. {delivery.why}.")
        else:
            typer.echo("Pushover: not set up.")
        signals = pulse.test_signals(runtime, web())
        for name, failed in signals.items():
            typer.echo(f"healthchecks.io, {name}: {'sent' if failed is None else f'not sent. {failed}'}.")
        # A signal starts the game-day check, which then waits for the next one.
        paused = pulse.pause_after_test(runtime, now, web()) if signals["game day"] is None else None
        if paused is not None:
            typer.echo(paused)
        return
    for line in status.alert_lines(runtime, now)[1:]:
        typer.echo(line.removeprefix("  "))


backup_app = typer.Typer(
    help="Backups of the archive and of the tables that can't be rebuilt, and restoring from one.",
    no_args_is_help=True,
)


def _no_target(runtime: Runtime) -> str | None:
    """Why nothing can be copied to the backup now, in words for a person. None if it can."""
    place = backup.target(runtime)
    if place is None:
        return (
            f"{backup.NOT_SET}. Add a [backup] table with `target` to {runtime.paths.settings_file}, "
            "naming a folder that exists"
        )
    return backup.missing(place)


@backup_app.command("daily")
def backup_daily(context: typer.Context) -> None:
    """Copy the archive files the backup doesn't have yet. The morning chain's back up step."""
    runtime: Runtime = context.obj
    why = _no_target(runtime)
    if why is not None:
        typer.echo(f"Nothing was backed up: {why}.")
        report_run(message=f"not backed up: {why.split('.')[0]}", partial=True)
        return
    result = backup.copy_archive(runtime, new_clock().now())
    place = backup.target(runtime)
    assert place is not None
    typer.echo(
        f"{result.copied:,} archive files copied to {place.archive} ({result.megabytes:.1f} MB). "
        f"The backup already had {result.already:,}."
    )
    if result.evicted:
        typer.echo(
            f"Warning: {result.evicted:,} more are only in iCloud, and were not copied again. In Finder, "
            f"right-click {place.root} and choose Keep Downloaded, so that a restore finds them on this Mac."
        )
    report_run(rows=result.copied, message=f"{result.copied:,} files copied, {result.megabytes:.1f} MB")


@backup_app.command("weekly")
def backup_weekly(context: typer.Context) -> None:
    """Export the tables that can't be rebuilt, and copy them to the backup with the seed files, the
    kept features and models, and a bundle of the repository. The Monday chain's export step."""
    runtime: Runtime = context.obj
    now = new_clock().now()
    made = backup.export(runtime, now)
    rows = sum(table.rows for table in made.exported)
    typer.echo(f"Exported {len(made.exported)} tables, {rows:,} rows, to {made.folder}.")
    why = _no_target(runtime)
    if why is not None:
        typer.echo(f"The export was not copied to the backup: {why}.")
        report_run(
            rows=len(made.exported), message=f"exported, not copied: {why.split('.')[0]}", partial=True
        )
        return
    copied = backup.copy_weekly(runtime, made, now)
    place = backup.target(runtime)
    assert place is not None
    typer.echo(
        f"Copied the export, {copied.seed_files} seed files and {copied.fitted.copied:,} files of kept "
        f"features and models ({copied.fitted.megabytes:.1f} MB) to {place.folder}."
    )
    if copied.bundle_problem is not None:
        typer.echo(f"The repository was not bundled: {copied.bundle_problem}.")
        report_run(rows=len(made.exported), message="copied, without the repository", partial=True)
        return
    typer.echo(f"Bundled the repository to {place.repository / backup.BUNDLE}.")
    report_run(rows=len(made.exported), message=f"{len(made.exported)} tables, {rows:,} rows")


def _age(now: datetime, then: datetime | None) -> str:
    if then is None:
        return "never"
    hours = (now - then).total_seconds() / 3600
    when = f"{then.astimezone(EASTERN):%b %-d at %-I:%M %p} Eastern"
    return f"{when}, {hours:.0f} hours ago" if hours < 48 else f"{when}, {hours / 24:.0f} days ago"


@backup_app.command("status")
def backup_status(context: typer.Context) -> None:
    """Show where the backup goes, and when the archive and the export were last copied there."""
    runtime: Runtime = context.obj
    now = new_clock().now()
    place = backup.target(runtime)
    state = backup.read_state(runtime.paths)
    if place is None:
        typer.echo(f"Target: not set. Add a [backup] table with `target` to {runtime.paths.settings_file}.")
    else:
        why = backup.missing(place)
        typer.echo(f"Target: {place.folder}" + (f" (can't be used now: {why})" if why else ""))
    typer.echo(f"Archive last copied: {_age(now, state.archive_at)}")
    if state.archive_at is not None:
        typer.echo(f"  The backup then held {state.archive_files:,} archive files.")
    typer.echo(f"Export last copied: {_age(now, state.export_at)}")


@backup_app.command("restore")
def backup_restore(
    context: typer.Context,
    to: Annotated[Path, typer.Option("--to", help="A new or empty folder to build the home folder in.")],
) -> None:
    """Build a home folder from the backup, and compare its database with the original.

    The archive is copied back, and the database is built from the migrations, the seed files and the
    newest export. Nothing in the real home folder is read or changed. This is the restore drill.
    """
    runtime: Runtime = context.obj
    restored = backup.restore(runtime, to)
    made = restored.export
    typer.echo(f"Restored to {restored.home}")
    typer.echo(
        f"  Archive: {restored.archive.copied:,} files, {restored.archive.megabytes:.1f} MB. "
        f"{restored.archive_hashed:,} of them were compared with their hashes."
    )
    typer.echo(
        f"  Kept features and models: {restored.fitted.copied:,} files, {restored.fitted.megabytes:.1f} MB."
    )
    typer.echo(
        f"  Database: built from the migrations, {restored.seeds} seed files and the export of "
        f"{made.exported_at.astimezone(EASTERN):%b %-d at %-I:%M %p} Eastern."
    )
    for table in restored.compared:
        typer.echo(f"    {table.name:<28}{table.rows:>10,} rows")
    if restored.to_build:
        rows = sum(table.rows for table in restored.to_build)
        typer.echo(
            f"  {len(restored.to_build)} tables are built from the archive and are empty here until it is "
            f"parsed again. They held {rows:,} rows in the original."
        )
    if restored.newer_files:
        typer.echo(
            f"  {restored.newer_files:,} archive files saved since the export were then added to the "
            "list of files."
        )
    for problem in restored.archive_problems[:MOST_PROBLEMS]:
        typer.echo(f"  Archive: {problem}", err=True)
    if len(restored.archive_problems) > MOST_PROBLEMS:
        typer.echo(f"  Archive: and {len(restored.archive_problems) - MOST_PROBLEMS:,} more.", err=True)
    for difference in restored.differences:
        typer.echo(f"  Database: {difference}", err=True)
    if restored.differences or restored.archive_problems:
        typer.echo("The restored copy does not match the original.", err=True)
        raise typer.Exit(1)
    typer.echo(
        f"Every one of the {len(restored.compared)} tables matches the original as it was at the export."
    )
    typer.echo(f"Delete {restored.home} when you have looked at it.")


def tidy_command(context: typer.Context) -> None:
    """Delete old job logs, old exports, old what-if and news runs and old draft overrides, compare a
    sample of archive files with their hashes, and list the files the database lacks. The Monday
    chain's tidy step."""
    runtime: Runtime = context.obj
    done = tidy.tidy(runtime, new_clock().now())
    typer.echo(
        f"Deleted {done.log_days_deleted} days of old job logs and {done.exports_deleted} old exports. "
        f"Compared {done.files_checked:,} archive files with their hashes."
    )
    words = f"{done.log_days_deleted} log days and {done.exports_deleted} exports deleted"
    if done.runs_deleted or done.drafts_deleted:
        typer.echo(
            f"Deleted {done.runs_deleted} old what-if and news runs and {done.drafts_deleted} old draft "
            "overrides."
        )
        words += f", {done.runs_deleted} runs and {done.drafts_deleted} drafts deleted"
    if done.files_listed or done.unfinished_deleted:
        typer.echo(
            f"Added {done.files_listed:,} archive files to the database's list, which lacked them, and "
            f"deleted {done.unfinished_deleted:,} unfinished files, left by saves that were stopped."
        )
        words += f", {done.files_listed} archive files listed"
    if done.problems:
        for problem in done.problems:
            typer.echo(problem, err=True)
        found = "1 problem" if len(done.problems) == 1 else f"{len(done.problems)} problems"
        typer.echo(f"{found}. `uv run swish live archive check` lists those of the archive again.", err=True)
        report_run(message=f"{found}. {done.problems[0]}")
        raise typer.Exit(1)
    deleted = done.log_days_deleted + done.exports_deleted + done.runs_deleted + done.drafts_deleted
    report_run(rows=deleted, message=words)


def request_runs_command(context: typer.Context) -> None:
    """Ask for the projection runs that are due: the scored runs whose cutoff has come, and a news
    run of each game whose injury listings, lineups, referees or tip time changed. The react lane
    runs this every minute, after the parsers and the pricer."""
    runtime: Runtime = context.obj
    done = request_runs.request(runtime.paths, runtime.settings, new_clock().now())
    for request in (*done.scored, *done.news):
        typer.echo(f"Asked for {request.words}.")
    for request in done.missed:
        typer.echo(f"Missed {request.words}: it wasn't started in time.")
    for request in done.dropped:
        typer.echo(f"Dropped {request.words}: its game tipped or is off the schedule.")
    typer.echo(done.message or "Nothing to ask for.")
    if done.message:
        report_run(rows=done.count, message=done.message)


def run_projections_command(context: typer.Context) -> None:
    """Work through the run queue: build each waiting game's features, simulate it, keep the run and
    price it. The run lane runs this every minute. A news run of a game that hasn't changed since
    its last run is skipped."""
    runtime: Runtime = context.obj
    done = projection_runs.run_projections(runtime, new_clock())
    if done.busy:
        typer.echo("Another program is working through the run queue.")
        return
    for line in done.lines:
        typer.echo(line)
    typer.echo(done.message or "Nothing was waiting.")
    # A request that failed is the queue's to tell of, with its game and its reason. The job itself
    # worked, so it ends partial and the watch job reads the queue.
    if done.message:
        report_run(rows=done.runs, message=done.message, partial=bool(done.failed))


def refit_command(
    context: typer.Context,
    day: Annotated[
        str | None,
        typer.Argument(help="The day the Monday chain runs it for. The week checked is always this one."),
    ] = None,
) -> None:
    """Check the week's fits and make them the active version: step 2 of the Monday chain.

    The features of the next game on the schedule are built with the fits, every kept fit is read
    back, the league's rates are counted again, and the game is simulated a few hundred times. If
    that holds, the fits become the active version in model.model_versions and every game still to
    tip is run again. If it doesn't, the command fails, nothing is made active, and the runs made
    until it passes say they read fits that weren't checked.
    """
    runtime: Runtime = context.obj
    try:
        done = refit.refit(runtime, new_clock().now())
    except refit.RefitError as error:
        typer.echo(str(error), err=True)
        report_run(message=str(error))
        raise typer.Exit(1) from None
    if done.version is None:
        typer.echo("No game is on the schedule, so there was nothing to check the week's fits on.")
        report_run(message="no game to check on")
        return
    typer.echo(
        f"The {done.fits} fits of the week of {done.monday.isoformat()} hold: game {done.game_id} was "
        f"built and simulated with them in {done.seconds:.1f} seconds. {done.version} is the active "
        "version."
    )
    report_run(rows=done.fits, message=f"{done.version} active, checked in {done.seconds:.1f} s")


def load_run_log(
    context: typer.Context,
    everything: Annotated[
        bool, typer.Option("--all", help="Read every file again, which rebuilds a table that was emptied.")
    ] = False,
) -> None:
    """Bring the database's copy of the run log up to date from the files the lanes write."""
    runtime: Runtime = context.obj
    written = job_runs.load(runtime.paths, everything)
    typer.echo(f"{written} {'run' if written == 1 else 'runs'} written to ops.job_runs.")


def deploy(
    context: typer.Context,
    commit: Annotated[
        str | None,
        typer.Option(
            "--commit",
            help="Deploy this commit, which must be on origin/main, and not the newest one. "
            "An earlier commit is a rollback.",
        ),
    ] = None,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Run the tests and rehearse the migrations, then stop. The live copy is fetched "
            "and otherwise left as it is.",
        ),
    ] = False,
    wait: Annotated[
        int,
        typer.Option(
            "--wait",
            min=0,
            help="How many seconds to wait for running live programs to end before giving up.",
        ),
    ] = deploying.DEFAULT_WAIT_SECONDS,
) -> None:
    """Move the live copy to the newest commit on main. Run it from the working clone.

    It tests that exact commit in a temporary copy, rehearses the migrations on a copy of the live
    database, then holds the live copy, moves it, rebuilds its environment, migrates the live
    database, loads the seed files and tags the commit. If a test fails, nothing changes.
    """
    runtime: Runtime = context.obj
    code = deploying.begin(runtime, SystemClock(), typer.echo, commit=commit, check=check, wait_seconds=wait)
    if code:
        raise typer.Exit(code)


def deploy_staged(
    context: typer.Context,
    commit: Annotated[str, typer.Option("--commit")],
    check: Annotated[bool, typer.Option("--check")] = False,
    wait: Annotated[int, typer.Option("--wait", min=0)] = deploying.DEFAULT_WAIT_SECONDS,
) -> None:
    """The second half of a deploy, which `swish deploy` starts from its test copy of the commit."""
    runtime: Runtime = context.obj
    deploying.finish(runtime, SystemClock(), typer.echo, commit=commit, check=check, wait_seconds=wait)
