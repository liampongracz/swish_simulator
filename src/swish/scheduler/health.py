"""The daily health summary: one line for each item, written by the morning chain's check step.

Each item is ok, warn or fail, with the counts behind it and, when it isn't ok, one line for the
morning message. The summary is written to a file under ``state/health`` first and then to
``ops.health_checks``, so the morning message has it even when the database doesn't.

The items so far are the ones whose components exist: pulls, credits, lanes, morning_chain,
game_files, backups and disk. Games, names, runs and model arrive with the parsers, the projections and
the backtest harness.

The game_files item is the collectors' audit of the last week of game files. A check on one file can't
see a play-by-play that ends on another score than the box score, a rotation whose stints don't fit the
game, or a tracking box score measured for part of the game, so a file like that is saved. The audit
finds it, and the item warns each morning until a person has added a row for it to the list of known
gaps, the record of which numbers are missing.
"""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from swish.collectors import audit, credits, planner, plans
from swish.collectors.sources import games, odds
from swish.common import EASTERN, LANES, Paths, Runtime, files
from swish.db import LONG_WAIT_SECONDS, transaction, visit, visit_log
from swish.scheduler import backup, lanes, queries, run_log

Status = Literal["ok", "warn", "fail"]
CHAIN = "morning_chain."
# The game_files item audits the games of this many days before the summary's day. A week covers the
# files a game gets a day or more late, such as a second pull or the stand-in for a blank summary.
AUDIT_DAYS = 7


@dataclass(frozen=True)
class Item:
    """One item of a day's summary."""

    item: str
    status: Status
    # The counts and figures behind the status.
    value: dict[str, Any]
    # One line for the morning message. None when the item is ok.
    message: str | None = None


def _many(count: int, thing: str) -> str:
    return f"{count:,} {thing}" if count == 1 else f"{count:,} {thing}s"


def pulls(runtime: Runtime, day: date, now: datetime) -> Item:
    """Yesterday's pulls: done, missed or failed, by source."""
    yesterday = day - timedelta(days=1)
    plan = plans.read_plan(runtime.paths, yesterday)
    if plan is None:
        return Item("pulls", "warn", {"day": str(yesterday), "planned": 0}, f"{yesterday} has no plan.")
    standings = planner.standings(runtime.paths, plan, runtime.settings.collectors.daily, now)
    by_source: dict[str, Counter[str]] = {}
    for pull in plan.pulls:
        by_source.setdefault(pull.source, Counter())[standings[pull.key].status.value] += 1
    total: Counter[str] = Counter()
    for counts in by_source.values():
        total.update(counts)
    value = {
        "day": str(yesterday),
        "planned": len(plan.pulls),
        "by_status": dict(total),
        "by_source": {source: dict(counts) for source, counts in sorted(by_source.items())},
    }
    wrong = total["missed"] + total["failed"]
    if not wrong:
        return Item("pulls", "ok", value)
    worst = ", ".join(
        f"{source} {counts['missed'] + counts['failed']}"
        for source, counts in sorted(by_source.items())
        if counts["missed"] + counts["failed"]
    )
    return Item(
        "pulls",
        "warn",
        value,
        f"Of yesterday's {_many(len(plan.pulls), 'pull')}, {total['missed']:,} were missed and "
        f"{total['failed']:,} failed ({worst}).",
    )


def odds_credits(runtime: Runtime, day: date, now: datetime) -> Item:
    """Yesterday's credits against the plan, and what is left against the reserve."""
    yesterday = day - timedelta(days=1)
    reserve = runtime.settings.collectors.odds.reserve_credits
    spent = credits.day_credits(runtime.paths, yesterday, runtime.settings.collectors.daily, now)
    left = odds.read_credits(runtime.paths)
    value: dict[str, Any] = {"day": str(yesterday), "reserve": reserve}
    if spent is not None:
        value |= {"planned": spent.planned, "charged": spent.charged}
    if left is not None:
        value |= {"remaining": left.remaining, "as_of": left.at.isoformat()}
    if left is not None and left.remaining < reserve:
        return Item(
            "credits",
            "fail",
            value,
            f"{left.remaining:,} Odds API credits remain, under the reserve of {reserve:,}.",
        )
    if spent is not None and spent.charged > spent.planned:
        return Item(
            "credits",
            "warn",
            value,
            f"Yesterday's odds were charged {spent.charged:,} credits against {spent.planned:,} planned.",
        )
    return Item("credits", "ok", value)


def lane_health(runtime: Runtime, day: date, now: datetime) -> Item:
    """Each lane's last start, the jobs that timed out and the longest wait for the database."""
    yesterday = day - timedelta(days=1)
    limit = timedelta(minutes=runtime.settings.jobs.alerts.lane_stopped_minutes)
    last: dict[str, str | None] = {}
    silent = []
    for lane in LANES:
        beat = lanes.heartbeat(runtime.paths, lane)
        last[lane] = beat.at.isoformat() if beat is not None else None
        if beat is None or now - beat.at > limit:
            silent.append(lane)
    timed_out = [run for run in run_log.read(runtime.paths, yesterday) if run.status == "timed_out"]
    waits = [note.waited_seconds for each in (yesterday, day) for note in visit_log.read(runtime.paths, each)]
    longest = max(waits, default=0.0)
    value = {
        "last_start": last,
        "timed_out": sorted({run.job_name for run in timed_out}),
        "longest_wait_seconds": round(longest, 1),
    }
    if silent:
        return Item("lanes", "fail", value, f"Cron is not starting: {', '.join(silent)}.")
    notes = []
    if timed_out:
        notes.append(f"{_many(len(timed_out), 'job')} ran into the time limit")
    if longest > LONG_WAIT_SECONDS:
        notes.append(f"one visit waited {longest:.0f} seconds for the database")
    if notes:
        return Item("lanes", "warn", value, f"Since yesterday morning {' and '.join(notes)}.")
    return Item("lanes", "ok", value)


def morning_chain(runtime: Runtime, day: date, now: datetime) -> Item:
    """When the day's chain started, how long each step took and what was skipped."""
    runs = [
        run
        for run in run_log.read(runtime.paths, day)
        if run.job_name.startswith(CHAIN) and run.target == day
    ]
    steps: dict[str, dict[str, Any]] = {}
    for run in runs:
        seconds = (run.finished_at - run.started_at).total_seconds() if run.finished_at else None
        steps[run.job_name.removeprefix(CHAIN)] = {
            "status": run.status,
            "tries": run.attempt,
            "seconds": round(seconds) if seconds is not None else None,
        }
    started = min((run.started_at for run in runs), default=None)
    value = {"started_at": started.isoformat() if started else None, "steps": steps}
    skipped = [name for name, step in steps.items() if step["status"] == "skipped"]
    failed = [name for name, step in steps.items() if step["status"] in run_log.FAILED]
    if failed or skipped:
        parts = []
        if failed:
            parts.append(f"{', '.join(failed)} failed")
        if skipped:
            parts.append(f"{', '.join(skipped)} was skipped")
        return Item("morning_chain", "fail", value, f"In this morning's chain {' and '.join(parts)}.")
    retried = [name for name, step in steps.items() if step["tries"] > 1]
    if retried:
        return Item(
            "morning_chain", "warn", value, f"This morning {', '.join(retried)} needed more than one try."
        )
    return Item("morning_chain", "ok", value)


def _finding(finding: audit.Finding) -> dict[str, str]:
    game = finding.game
    return {
        "game_id": game.game_id,
        "game": f"{game.away} at {game.home}",
        "day": str(game.day),
        "file": games.NAMES[finding.file.source, finding.file.endpoint],
        "problem": finding.problem,
    }


def game_files(runtime: Runtime, day: date, now: datetime) -> Item:
    """The audit of the last week's game files: what is new, what the list of known gaps already has,
    and the rows of that list that no longer hold."""
    first, last = day - timedelta(days=AUDIT_DAYS), day - timedelta(days=1)
    report = audit.audit(runtime.paths, first, last)
    new = [_finding(finding) for finding in report.new]
    stale = [
        {
            "game_id": each.gap.game_id,
            "game": each.gap.game,
            "file": games.NAMES.get((each.gap.source, each.gap.endpoint), each.gap.file),
            "why": each.why,
        }
        for each in report.stale
    ]
    value = {
        "from": str(first),
        "to": str(last),
        "games": report.games,
        "files_read": report.files_read,
        "new": new,
        "known": len(report.known),
        "stale": stale,
    }
    if report.clean:
        return Item("game_files", "ok", value)
    found = []
    if new:
        first_one = new[0]
        such_as = f"{first_one['day']} {first_one['game']}, {first_one['file']}: {first_one['problem']}"
        found.append(f"{_many(len(new), 'new problem')} ({'such as ' if len(new) > 1 else ''}{such_as})")
    if stale:
        holds = "holds" if len(stale) == 1 else "hold"
        found.append(f"{_many(len(stale), 'row')} of the list of known gaps that no longer {holds}")
    return Item(
        "game_files",
        "warn",
        value,
        f"The audit of the game files from {first} to {last} found {' and '.join(found)}. "
        f"`uv run swish live collect audit --from {first} --to {last}` lists them.",
    )


def _size(folder: Path) -> int:
    total = 0
    for file in folder.rglob("*"):
        try:
            if file.is_file():
                total += file.stat().st_size
        except OSError:
            continue
    return total


def disk(runtime: Runtime, day: date, now: datetime) -> Item:
    """Free space, and the size of the archive and the database."""
    paths = runtime.paths
    least = runtime.settings.jobs.alerts.min_free_gb
    free = files.free_gb(paths.data)
    database = paths.database_file.stat().st_size if paths.database_file.is_file() else 0
    value = {
        "free_gb": round(free, 1),
        "archive_gb": round(_size(paths.archive) / 1e9, 2),
        "database_gb": round(database / 1e9, 2),
    }
    if free < least:
        return Item("disk", "fail", value, f"{free:.0f} GB of disk is free, under the {least} GB needed.")
    return Item("disk", "ok", value)


def backups(runtime: Runtime, day: date, now: datetime) -> Item:
    """The age of the newest copy of the archive in the backup, and of the weekly export."""
    state = backup.read_state(runtime.paths)
    place = backup.target(runtime)
    value: dict[str, Any] = {
        "target_set": place is not None,
        "archive_at": state.archive_at.isoformat() if state.archive_at else None,
        "archive_files": state.archive_files,
        "export_at": state.export_at.isoformat() if state.export_at else None,
    }
    if place is None:
        return Item(
            "backups",
            "warn",
            value,
            "No backup target is set, so the archive has only the copy on this laptop.",
        )
    if state.archive_at is None:
        return Item("backups", "warn", value, "The archive has not been backed up yet.")
    age = now - state.archive_at
    value["archive_age_hours"] = round(age.total_seconds() / 3600, 1)
    if age > timedelta(hours=runtime.settings.jobs.alerts.backup_old_hours):
        days = age.total_seconds() / 86400
        old = f"{days:.0f} days" if days >= 2 else f"{age.total_seconds() / 3600:.0f} hours"
        # A week without a copy is more than a drive left unplugged over a weekend.
        status: Status = "fail" if age > timedelta(days=7) else "warn"
        return Item("backups", status, value, f"The newest backup of the archive is {old} old.")
    if state.export_at is not None and now - state.export_at > timedelta(days=9):
        weeks = (now - state.export_at).days
        return Item("backups", "warn", value, f"The last weekly export in the backup is {weeks} days old.")
    return Item("backups", "ok", value)


ITEMS = (pulls, odds_credits, lane_health, morning_chain, game_files, backups, disk)


def summarize(runtime: Runtime, day: date, now: datetime) -> list[Item]:
    """Every item of the day's summary. An item that can't be worked out is a failed item saying so."""
    found = []
    for work in ITEMS:
        try:
            found.append(work(runtime, day, now))
        except Exception as error:
            name = {"odds_credits": "credits", "lane_health": "lanes"}.get(work.__name__, work.__name__)
            found.append(Item(name, "fail", {}, f"The {name} check broke: {type(error).__name__}: {error}"))
    return found


def write(paths: Paths, day: date, items: list[Item], now: datetime) -> None:
    """Keep the day's summary in its file, which the morning message reads."""
    file = paths.writable(paths.health_file(day))
    file.parent.mkdir(parents=True, exist_ok=True)
    record = {"day": str(day), "computed_at": now.isoformat(), "items": [asdict(item) for item in items]}
    staged = file.with_suffix(".json.new")
    staged.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    staged.replace(file)


def read(paths: Paths, day: date) -> list[Item] | None:
    """The day's summary as it was written. None if the check step hasn't run for the day."""
    try:
        record = json.loads(paths.health_file(day).read_text(encoding="utf-8"))
        return [Item(**item) for item in record["items"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def row_of(day: date, item: Item, now: datetime) -> tuple[Any, ...]:
    """One row of ops.health_checks, in the order ``queries.upsert_health_checks`` expects."""
    return (day, item.item, item.status, json.dumps(item.value), item.message, now)


def load(paths: Paths, day: date, items: list[Item], now: datetime) -> None:
    """Write the day's summary to ops.health_checks. Writing a day again replaces it."""
    values = [value for item in items for value in row_of(day, item, now)]
    with visit(paths) as db, transaction(db):
        db.execute(queries.upsert_health_checks(len(items)), values)


def line(item: Item) -> str:
    """An item as `swish health` prints it."""
    return f"  {item.status:<5}{item.item:<15}{item.message or ''}".rstrip()


def chain_finished_at(runtime: Runtime, day: date) -> datetime | None:
    """When the last step of the day's chain ended well. None if a step is still to come."""
    done = [
        run
        for run in run_log.read(runtime.paths, day)
        if run.job_name.startswith(CHAIN) and run.target == day and run.done
    ]
    steps = {name for name in runtime.settings.jobs.jobs if name.startswith(CHAIN)}
    if not steps or {run.job_name for run in done} != steps:
        return None
    return max((run.finished_at for run in done if run.finished_at), default=None)


def eastern_day(now: datetime) -> date:
    return now.astimezone(EASTERN).date()
