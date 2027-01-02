"""The daily health summary: one line for each item, written by the morning chain's check step.

Each item is ok, warn or fail, with the counts behind it and, when it isn't ok, one line for the
morning message. The summary is written to a file under ``state/health`` first and then to
``ops.health_checks``, so the morning message has it even when the database doesn't.

The items are pulls, games, names, coaches, credits, lanes, morning_chain, game_files, runs, model,
drift, backups and disk.

The runs item is yesterday's run queue: the scored runs made, missed and failed, the news runs, and
the longest a run waited to start. The model item is the week's fits: the version that last passed
the Monday check, and whether it is this week's.

The drift item is the live results of the last 30 days: the flagged bets' closing line value, the
coverage of the players' ranges and the bias. The morning's scoring works them out
(``swish.backtest.drift``) and leaves them in a file, which is all that is read here. While there are
too few results to judge, the item is ok and says how many there are.

The games item is the parsers' side of the morning: the games loaded, the games held, and the files a
parser hasn't read or couldn't read. A held game is spoken of on the morning it is first held, and
stays on the held list after that. The names item counts the names that wait for a match, and speaks
when there are more than the last summary had. The coaches item sets the head coach the NBA's newest
rosters name against the list kept by hand, and speaks until the list is right.

The game_files item is the collectors' audit of the season's game files so far. A check on one file
can't see a play-by-play that ends on another score than the box score, a rotation whose stints don't
fit the game, or a tracking box score measured for part of the game, so a file like that is saved. The
audit finds it, and it finds the file the archive has no good copy of. The daily run asks for such a
file again each day and, when that doesn't help, adds it to the list of known gaps by itself. So the
item is quiet while a file is being asked for again, and speaks on the morning a file was listed, and
about what the daily run doesn't deal with: a game that was never collected, a row of the list that no
longer holds, and more files at once than the daily run takes on.
"""

import json
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

import duckdb

from swish.collectors import audit, credits, gaps, planner, plans
from swish.collectors import watch as game_watch
from swish.collectors.sources import games, nba, odds, schedule
from swish.common import EASTERN, LANES, GapSettings, Paths, Runtime, files, write_whole
from swish.db import LONG_WAIT_SECONDS, read_snapshot, transaction, visit, visit_log
from swish.features import read_registry, refit_day
from swish.parsers import coaches
from swish.parsers import standing as parsers
from swish.scheduler import backup, lanes, queries, queue, refit, run_log

Status = Literal["ok", "warn", "fail"]
CHAIN = "morning_chain."
# Outside a season the game_files item audits the games of this many days before the summary's day.
AUDIT_DAYS = 7
# The game_files item looks this many days back for the last summary, to say what was listed since.
_LOOK_BACK_DAYS = 14


@dataclass(frozen=True)
class Item:
    """One item of a day's summary."""

    item: str
    status: Status
    # The counts and figures behind the status.
    value: dict[str, Any]
    # One line for the morning message, which leaves out what an ok item says. An ok item has one only
    # where there is something to say of it.
    message: str | None = None


def _many(count: int, thing: str) -> str:
    return f"{count:,} {thing}" if count == 1 else f"{count:,} {thing}s"


def _asked_again(
    plan: plans.DayPlan, standings: dict[str, planner.Standing], rules: GapSettings
) -> list[plans.PlannedPull]:
    """The failed pulls of a day that need nothing from a person: a file or two of a game whose others
    came, which the source gave part of. The daily run asks for each again by itself, and the
    game_files item speaks up if a week of asking doesn't bring a whole one. A game with no good file
    at all isn't among them, and neither is any if there are more than the daily run takes on, which
    is a change at the source and not a file that came late."""
    came = {
        pull.game_id
        for pull in plan.pulls
        # The day's own files, such as the schedule, are of no game, and their failures are warned of.
        if pull.game_id is not None
        and standings[pull.key].status in (planner.Status.DONE, planner.Status.UNCHANGED)
    }
    found = [
        pull
        for pull in plan.pulls
        if pull.game_id in came
        and pull.expires_at is None
        and standings[pull.key].status is planner.Status.FAILED
        and standings[pull.key].turned_down
    ]
    return found if len(found) <= rules.recheck_at_most else []


# On a game day every injury report has come: all 57 of each day from 1 to 31 December 2026. The host gives
# the same answer, 403, for a report it doesn't have and to a computer it turns away. So when more than this
# share of a game day's reports weren't there, the second is the likelier reason.
_REPORTS_NOT_THERE = 0.1


def _reports_not_there(paths: Paths, day: date, by_status: Counter[str]) -> str | None:
    """What to say when the NBA's host said it has none, or few, of a game day's injury reports."""
    planned, absent = by_status.total(), by_status[planner.Status.UNAVAILABLE.value]
    is_game_day = any(
        game.day == day and not game.postponed for each in schedule.load_all(paths) for game in each.games
    )
    if not is_game_day or absent <= planned * _REPORTS_NOT_THERE:
        return None
    return (
        f"The NBA's host said it doesn't have {absent:,} of yesterday's {_many(planned, 'injury report')}, "
        "which is also how it turns a computer away. Once it answers again, `uv run swish live collect "
        f"backfill injuries --from {day} --to {day}` fetches them."
    )


def pulls(runtime: Runtime, day: date, now: datetime) -> Item:
    """Yesterday's pulls: done, missed or failed, by source. The failed ones that are asked for again
    without anybody's help are counted and not warned of. Injury reports the host said it doesn't have
    are warned of when they are many."""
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
    again = Counter(pull.source for pull in _asked_again(plan, standings, runtime.settings.collectors.gaps))
    value = {
        "day": str(yesterday),
        "planned": len(plan.pulls),
        "by_status": dict(total),
        "by_source": {source: dict(counts) for source, counts in sorted(by_source.items())},
        "asked_again": again.total(),
    }
    wrong = {
        source: counts["missed"] + counts["failed"] - again[source] for source, counts in by_source.items()
    }
    said = []
    if any(wrong.values()):
        worst = ", ".join(f"{source} {count}" for source, count in sorted(wrong.items()) if count)
        said.append(
            f"Of yesterday's {_many(len(plan.pulls), 'pull')}, {total['missed']:,} were missed and "
            f"{total['failed'] - again.total():,} failed ({worst})."
        )
    reports = by_source.get(nba.INJURY_SOURCE, Counter())
    if (not_there := _reports_not_there(runtime.paths, yesterday, reports)) is not None:
        said.append(not_there)
    return Item("pulls", "warn" if said else "ok", value, " ".join(said) or None)


# How many games or files a message names before it only counts them.
_NAMED = 3


def _by_parser(counts: dict[str, int]) -> str:
    return ", ".join(f"{name} {count:,}" for name, count in sorted(counts.items()))


class _Copy:
    """What the items of one summary read from the database: one copy of it, made when the first of them
    asks, so that a summary takes one short turn at the database and not one for each item. Where the
    parsers stand is worked out once as well, for the two items that say it."""

    def __init__(self, runtime: Runtime, opened: ExitStack) -> None:
        self.runtime = runtime
        self.opened = opened
        self.standing: parsers.Standing | None = None

    @cached_property
    def db(self) -> duckdb.DuckDBPyConnection:
        return self.opened.enter_context(read_snapshot(self.runtime.paths))


# The copy that the summary being worked out reads.
_copy: ContextVar[_Copy | None] = ContextVar("the summary's copy of the database", default=None)


@contextmanager
def _reading(runtime: Runtime) -> Iterator[_Copy]:
    """The summary's copy of the database, or one of its own for an item that is worked out alone."""
    if (shared := _copy.get()) is not None:
        yield shared
        return
    with ExitStack() as opened:
        yield _Copy(runtime, opened)


def _parsers(runtime: Runtime, now: datetime) -> parsers.Standing | None:
    """Where the parsers stand. None in a home whose database hasn't been made yet."""
    if not runtime.paths.database_file.exists():
        return None
    with _reading(runtime) as copy:
        if copy.standing is None:
            copy.standing = parsers.standing(copy.db, runtime.settings.parsers.versions, now)
        return copy.standing


def game_loads(runtime: Runtime, day: date, now: datetime) -> Item:
    """The parsers: games loaded and held, and the files not read or not readable."""
    found = _parsers(runtime, now)
    if found is None:
        return Item("games", "warn", {}, "The database hasn't been made yet, so no game is loaded.")
    new = [game for game in found.held if game.is_new]
    value = {
        "loaded": found.loaded,
        "held": len(found.held),
        "newly_held": [
            {"game": game.game_id, "day": str(game.game_date), "step": game.step, "why": game.message}
            for game in new
        ],
        "not_tried": found.not_tried,
        "files_waiting": found.waiting,
        "files_failed": found.failed,
    }
    said = []
    if new:
        named = ", ".join(f"{game.game_id} at {game.step}" for game in new[:_NAMED])
        more = f" and {len(new) - _NAMED} more" if len(new) > _NAMED else ""
        said.append(
            f"{_many(len(new), 'game')} newly held: {named}{more}. `swish parse held` gives each reason."
        )
    if found.not_tried:
        said.append(
            f"{_many(found.not_tried, 'final game')} from before yesterday "
            f"{'has' if found.not_tried == 1 else 'have'} never been loaded. `swish parse daily` loads a "
            "game once its box score is in the archive."
        )
    if found.waiting:
        said.append(
            f"Files waiting over an hour to be read: {_by_parser(found.waiting)}. `swish parse daily` "
            "reads them."
        )
    if found.failed:
        said.append(
            f"Files that couldn't be read: {_by_parser(found.failed)}. `swish parse status` counts them, "
            "and ops.source_files.parse_error has each reason."
        )
    return Item("games", "warn" if said else "ok", value, " ".join(said) or None)


def _last_value(paths: Paths, day: date, item: str) -> dict[str, Any] | None:
    """What an item said in the summary before this day's. None if no summary of the last days has it."""
    for back in range(1, _LOOK_BACK_DAYS + 1):
        for found in read(paths, day - timedelta(days=back)) or []:
            if found.item == item:
                return found.value
    return None


def waiting_names(runtime: Runtime, day: date, now: datetime) -> Item:
    """The names on injury reports and prop odds that wait for a match to a player."""
    found = _parsers(runtime, now)
    if found is None:
        return Item("names", "ok", {})
    waiting = sum(found.names_waiting.values())
    value = {"waiting": waiting, "by_source": found.names_waiting}
    before = _last_value(runtime.paths, day, "names")
    if waiting <= (before or {}).get("waiting", 0):
        return Item("names", "ok", value)
    return Item(
        "names",
        "warn",
        value,
        f"{_many(waiting, 'name')} {'waits' if waiting == 1 else 'wait'} for a match to a player "
        f"({_by_parser(found.names_waiting)}). `swish parse names` lists them, and a line in "
        "database/seeds/ref.player_names.csv matches one.",
    )


def head_coaches(runtime: Runtime, day: date, now: datetime) -> Item:
    """The teams whose head coach on the NBA's newest roster isn't the one ref.coach_spells has."""
    if not runtime.paths.database_file.exists():
        return Item("coaches", "ok", {})
    with _reading(runtime) as copy:
        found = coaches.check(copy.db, runtime.paths)
    value = {"teams": found.teams, "differ": [asdict(one) for one in found.differ]}
    if not found.differ:
        return Item("coaches", "ok", value)
    said = ", ".join(
        f"{one.team} has {one.named or 'nobody'} and the list {one.listed or 'nobody'}"
        for one in found.differ
    )
    return Item(
        "coaches",
        "warn",
        value,
        f"The NBA's rosters name another head coach than the list: {said}. "
        "database/seeds/ref.coach_spells.csv needs the day the old one's time ended and a row for the "
        "new one.",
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


def run_queue(runtime: Runtime, day: date, now: datetime) -> Item:
    """Yesterday's run queue: how the scored runs and the news runs ended, which are still open, and
    the longest a run of each kind waited to start after it was due. What-if runs are counted apart
    and judged by nobody here: a person asked for each and saw how it ended."""
    yesterday = day - timedelta(days=1)
    if not runtime.paths.database_file.exists():
        return Item("runs", "ok", {"day": str(yesterday)})
    start = datetime.combine(yesterday, datetime.min.time(), tzinfo=EASTERN)
    end = datetime.combine(day, datetime.min.time(), tzinfo=EASTERN)
    with _reading(runtime) as copy:
        found = copy.db.execute(queries.REQUESTS_OF_DAY, [start, end]).fetchall()
    families: dict[str, Counter[str]] = {"scored": Counter(), "news": Counter(), "what_if": Counter()}
    longest = {"scored": 0.0, "news": 0.0, "what_if": 0.0}
    for family, status, count, waited in found:
        families[str(family)][str(status)] += int(count)
        longest[str(family)] = max(longest[str(family)], float(waited or 0.0))
    scored, news = families["scored"], families["news"]
    value = {
        "day": str(yesterday),
        "scored": dict(scored),
        "news": dict(news),
        "what_if": dict(families["what_if"]),
        "longest_wait_seconds": round(max(longest["scored"], longest["news"])),
        "longest_scored_wait_seconds": round(longest["scored"]),
    }
    wrong = []
    if scored[queue.MISSED]:
        was = "was" if scored[queue.MISSED] == 1 else "were"
        wrong.append(f"{_many(scored[queue.MISSED], 'scored run')} {was} missed")
    if scored[queue.FAILED]:
        wrong.append(f"{_many(scored[queue.FAILED], 'scored run')} failed")
    if wrong:
        return Item("runs", "fail", value, f"Yesterday {' and '.join(wrong)}.")
    notes = []
    if news[queue.FAILED]:
        notes.append(f"{_many(news[queue.FAILED], 'news run')} failed")
    # A request of yesterday that hasn't ended by the morning: the run lane or the react lane has
    # stopped, or a run never came back.
    open_now = sum(family[status] for family in (scored, news) for status in (queue.WAITING, queue.RUNNING))
    if open_now:
        notes.append(f"{_many(open_now, 'run')} {'is' if open_now == 1 else 'are'} still waiting or running")
    alerts = runtime.settings.jobs.alerts
    for family, limit in (("scored", alerts.scored_wait_minutes), ("news", alerts.queue_wait_minutes)):
        if longest[family] > limit * 60:
            notes.append(f"a {family} run waited {longest[family] / 60:.0f} minutes to start")
    if notes:
        return Item("runs", "warn", value, f"Yesterday {' and '.join(notes)}.")
    return Item("runs", "ok", value)


def fitted_model(runtime: Runtime, day: date, now: datetime) -> Item:
    """The week's fits: the version that last passed the Monday check, and whether it is that of the
    summary's week. On a Monday the check comes after this summary, so last week's still counts. A
    summary worked out days later may find a later week's, which is as good."""
    if not runtime.paths.database_file.exists():
        return Item("model", "ok", {})
    feature_set = read_registry(runtime.settings.features).feature_set_id
    monday = day - timedelta(days=day.weekday())
    with _reading(runtime) as copy:
        active = refit.active_version(copy.db)
    wanted = refit.version_of(feature_set, monday)
    since = monday - timedelta(weeks=1) if day == monday else monday
    weeks = max((refit_day(now) - since).days // 7, 0)
    current = [refit.version_of(feature_set, since + timedelta(weeks=n)) for n in range(weeks + 1)]
    value = {"active": active, "wanted": wanted, "checked_by": refit.REFIT_JOB}
    if refit.REFIT_JOB not in runtime.settings.jobs.jobs or active in current:
        return Item("model", "ok", value)
    have = f"The last that did are {active}." if active else "None has yet."
    return Item(
        "model",
        "warn",
        value,
        f"The fits of the week of {monday.isoformat()} haven't passed the Monday check, and each run "
        f"says so in its record. {have} `uv run swish live run {refit.REFIT_JOB}` checks them now.",
    )


# The drift file is a morning's. One this many days old means the scoring has stopped writing it.
_DRIFT_OLD_DAYS = 3
_DRIFT_WORDS = {
    "clv": "bets",
    "coverage_50": "player-games",
    "coverage_80": "player-games",
    "bias": "games",
}


def drift(runtime: Runtime, day: date, now: datetime) -> Item:
    """Whether the live results of the last 30 days have drifted, by the file the morning's scoring
    wrote. It fails or warns as its worst check does, and says each that isn't ok."""
    try:
        record = json.loads(runtime.paths.drift_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Item("drift", "ok", {}, "Not worked out yet. `swish backtest live` does it each morning.")
    checks = record["checks"]
    value = {
        "day": record["day"],
        "from": record["from"],
        "to": record["to"],
        "checks": [
            {name: one[name] for name in ("check", "stat", "status", "n", "value") if one[name] is not None}
            for one in checks
        ],
    }
    if (old := (day - date.fromisoformat(record["day"])).days) >= _DRIFT_OLD_DAYS:
        return Item("drift", "warn", value, f"The drift alarm was last worked out {old} days ago.")
    wrong = [one for one in checks if one["status"] != "ok"]
    if wrong:
        status: Status = "fail" if any(one["status"] == "fail" for one in wrong) else "warn"
        return Item("drift", status, value, " ".join(str(one["says"]) for one in wrong))
    # The fewest there are of each kind of thing a check waits for.
    waiting: dict[str, dict[str, Any]] = {}
    for one in checks:
        word = _DRIFT_WORDS.get(one["check"])
        if word is not None and one["gathering"] and one["n"] <= waiting.get(word, one)["n"]:
            waiting[word] = one
    if not waiting:
        return Item("drift", "ok", value)
    counts = ", ".join(f"{one['n']:,}/{one['needed']:,} {word}" for word, one in waiting.items())
    return Item("drift", "ok", value, f"Gathering sample ({counts}).")


def _finding(finding: audit.Finding) -> dict[str, str]:
    game = finding.game
    return {
        "game_id": game.game_id,
        "game": f"{game.away} at {game.home}",
        "day": str(game.day),
        "file": games.NAMES[finding.file.source, finding.file.endpoint],
        "problem": finding.problem,
    }


def _open(each: game_watch.Open) -> dict[str, Any]:
    game = each.game
    return {
        "game_id": game.game_id,
        "game": f"{game.away} at {game.home}",
        "day": str(game.day),
        "file": games.NAMES[each.file.source, each.file.endpoint],
        "problem": each.problem or "the archive holds no good copy of it",
        "days_asked": len(each.asked_on),
    }


def _gap(gap: gaps.Gap) -> dict[str, Any]:
    return {
        "game_id": gap.game_id,
        "game": gap.game,
        "day": str(gap.game_date),
        "file": games.NAMES.get((gap.source, gap.endpoint), f"{gap.source}/{gap.endpoint}"),
        "kind": gap.kind.value,
        "by_swish": gap.automatic,
    }


def _last_summary_at(paths: Paths, day: date, now: datetime) -> datetime:
    """When the summary before this day's was worked out. A day ago, if none is kept."""
    for back in range(1, _LOOK_BACK_DAYS + 1):
        try:
            record = json.loads(paths.health_file(day - timedelta(days=back)).read_text(encoding="utf-8"))
            return datetime.fromisoformat(record["computed_at"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return now - timedelta(days=1)


def _such_as(found: list[dict[str, Any]], what: str) -> str:
    one = found[0]
    return f"{'such as ' if len(found) > 1 else ''}{one['day']} {one['game']}, {one['file']}: {one[what]}"


def game_files(runtime: Runtime, day: date, now: datetime) -> Item:
    """The audit of the season's game files so far, and what the daily run did about what it found.

    The value holds what is new, what is missing, what the list of known gaps already has and the rows
    of that list that no longer hold. The item warns of what the daily run doesn't deal with by itself.
    In dev it is about live's archive, like the list and the audit command: dev's own is a scratch space.
    """
    paths = runtime.paths.of_record()
    rules = runtime.settings.collectors.gaps
    schedules = schedule.load_all(paths)
    span = game_watch.window(schedules, day)
    first, last = span or (day - timedelta(days=AUDIT_DAYS), day - timedelta(days=1))
    report = audit.audit(paths, first, last)

    open_now = game_watch.open_files(paths, report)
    flood = game_watch.too_many(open_now, rules)
    # Only the copy that keeps the archive of record asks again and lists.
    waiting = (
        [each for each in open_now if len(each.asked_on) < rules.list_after_days]
        if paths.keeps_the_record and not flood
        else []
    )
    left = [_open(each) for each in open_now if each not in waiting]
    never = sorted(
        {each.game.game_id: each.game for each in report.missing if not each.collected}.values(),
        key=lambda game: (game.day, game.game_id),
    )
    # Last night's games are the daily run's to fetch, and the pulls item says when it couldn't.
    never = [game for game in never if game.day < last]
    since = _last_summary_at(runtime.paths, day, now)
    listed = [_gap(gap) | {"reason": gap.reason} for gap, _ in gaps.listed_since(paths, since)]
    in_report = {each.gap.file for each in report.stale}
    stale = [_gap(each.gap) | {"why": each.why} for each in report.stale]
    stale += [
        _gap(each.gap) | {"why": each.why}
        for each in game_watch.repaired(paths, schedules)
        if each.gap.file not in in_report
    ]
    value = {
        "from": str(first),
        "to": str(last),
        "games": report.games,
        "files_read": report.files_read,
        "new": [_finding(finding) for finding in report.new],
        "missing": sum(1 for each in report.missing if each.collected),
        "known": len(report.known),
        "asked_again": len(waiting),
        "left": left,
        "listed": listed,
        "stale": stale,
        "never_collected": [
            {"game_id": game.game_id, "game": f"{game.away} at {game.home}", "day": str(game.day)}
            for game in never
        ],
    }
    said = []
    if listed:
        was = "was" if len(listed) == 1 else "were"
        said.append(
            f"{_many(len(listed), 'game file')} {was} added to the list of known gaps, after "
            f"{rules.list_after_days} days of asking the NBA for a whole one ({_such_as(listed, 'kind')}). "
            "Nothing needs doing. `uv run swish live collect gaps` shows them."
        )
    if left:
        if flood:
            why = (
                f"That is more than the daily run takes on by itself, which is {rules.recheck_at_most}, "
                "so it has listed none of them: this many at once is usually a change at the NBA or a "
                "mistake in a check."
            )
        else:
            why = "The daily run hasn't dealt with them."
        are = "is" if len(left) == 1 else "are"
        said.append(
            f"{_many(len(left), 'game file')} from {first} to {last} {are} missing or incomplete "
            f"({_such_as(left, 'problem')}). {why} "
            f"`uv run swish live collect audit --from {first} --to {last}` lists them."
        )
    # A row swish listed by itself is taken off by the daily run. A row a person listed is a person's.
    by_hand = [each for each in stale if not each["by_swish"]]
    if by_hand:
        holds = "holds" if len(by_hand) == 1 else "hold"
        said.append(
            f"{_many(len(by_hand), 'row')} of the list of known gaps no longer {holds} "
            f"({_such_as(by_hand, 'why')}). Take each out of database/seeds/ops.source_gaps.csv, or "
            "change its kind if the copy still has something wrong."
        )
    if never:
        have = "has" if len(never) == 1 else "have"
        said.append(
            f"{_many(len(never), 'finished game')} from {never[0].day} to {never[-1].day} {have} no files "
            f"at all. `uv run swish live collect games --from {never[0].day} --to {never[-1].day}` "
            "fetches them."
        )
    if not said:
        return Item("game_files", "ok", value)
    return Item("game_files", "warn", value, " ".join(said))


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
        # Rounded down, so that it is never said to be the very number it is under.
        return Item("disk", "fail", value, f"{int(free)} GB of disk is free, under the {least} GB needed.")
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
    if state.export_at is None:
        return Item(
            "backups",
            "warn",
            value,
            "No weekly export has been copied to the backup yet. Run `uv run swish live backup weekly`.",
        )
    if now - state.export_at > timedelta(days=9):
        weeks = (now - state.export_at).days
        return Item("backups", "warn", value, f"The last weekly export in the backup is {weeks} days old.")
    return Item("backups", "ok", value)


ITEMS = (
    pulls,
    game_loads,
    waiting_names,
    head_coaches,
    odds_credits,
    lane_health,
    morning_chain,
    game_files,
    run_queue,
    fitted_model,
    drift,
    backups,
    disk,
)


# The items whose function has another name than the item.
_ITEM_NAMES = {
    "game_loads": "games",
    "waiting_names": "names",
    "head_coaches": "coaches",
    "odds_credits": "credits",
    "lane_health": "lanes",
    "run_queue": "runs",
    "fitted_model": "model",
}


def summarize(runtime: Runtime, day: date, now: datetime) -> list[Item]:
    """Every item of the day's summary. An item that can't be worked out is a failed item saying so."""
    found = []
    with ExitStack() as opened:
        token = _copy.set(_Copy(runtime, opened))
        try:
            for work in ITEMS:
                try:
                    found.append(work(runtime, day, now))
                except Exception as error:
                    name = _ITEM_NAMES.get(work.__name__, work.__name__)
                    broke = f"The {name} check broke: {type(error).__name__}: {error}"
                    found.append(Item(name, "fail", {}, broke))
        finally:
            _copy.reset(token)
    return found


def write(paths: Paths, day: date, items: list[Item], now: datetime) -> None:
    """Keep the day's summary in its file, which the morning message reads."""
    record = {"day": str(day), "computed_at": now.isoformat(), "items": [asdict(item) for item in items]}
    write_whole(paths.writable(paths.health_file(day)), json.dumps(record, indent=1) + "\n")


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
