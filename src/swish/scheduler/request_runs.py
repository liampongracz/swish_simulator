"""Request runs: the react lane's job that fills the run queue, every minute.

The design is in the Scheduler tab, under "When projections are run" and "What counts as news".
What was chosen is in docs/decisions/2026-12-19-the-run-queue.md.

It runs after the parsers and the pricer, so what it looks at is what the minute's files said. In
one visit to the database it:

1. Drops the waiting requests of games that tipped or came off the schedule, and marks as missed a
   scored request that wasn't started in time.
2. Asks for the scored runs whose cutoff has come: the morning, afternoon and pre-tip run of each
   game, at the cutoffs ``swish.common.runs`` gives, which are the backtests' own. A run is due to
   start once the files pulled for its cutoff are read, and five minutes after the cutoff at the
   latest.
3. Asks for a news run of each game whose injury listings, posted lineups, referees or tip time
   changed since the minute before, and of every game still to tip when the morning update finishes
   late or a new model is made active. It keeps what it saw in a file, as short hashes.
4. Writes the queue down in its file, for the watch job and ``swish status``.

A new odds snapshot is never news: the pricer prices the stored run against it.
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import duckdb

from swish.archive import path_in_manifest
from swish.collectors import planner, plans
from swish.common import EASTERN, Paths, Settings, runs, write_whole
from swish.db import visit
from swish.scheduler import queries, queue, run_log
from swish.scheduler.queue import Request

# The morning chain's step that brings the features up to date.
UPDATE_JOB = "morning_chain.update"

# What a game's news is looked for in, in the order a request names its reason.
_WATCHED = (queue.INJURY_REPORT, queue.LINEUPS, queue.REFEREES, queue.SCHEDULE)


@dataclass(frozen=True)
class Game:
    """A game still to be played, as the schedule has it."""

    game_id: str
    game_date: date
    tip_at: datetime


@dataclass(frozen=True)
class Requested:
    """What one minute's look did to the queue."""

    scored: tuple[Request, ...] = ()
    news: tuple[Request, ...] = ()
    missed: tuple[Request, ...] = ()
    dropped: tuple[Request, ...] = ()

    @property
    def count(self) -> int:
        return len(self.scored) + len(self.news)

    @property
    def message(self) -> str | None:
        """What the run log says of the minute. None for a minute in which nothing happened."""
        parts = []
        for found, thing in (
            (self.scored, "scored run"),
            (self.news, "news run"),
        ):
            if found:
                parts.append(f"{len(found)} {thing}{'' if len(found) == 1 else 's'} asked for")
        if self.missed:
            parts.append(f"{len(self.missed)} scored run{'' if len(self.missed) == 1 else 's'} missed")
        if self.dropped:
            parts.append(f"{len(self.dropped)} request{'' if len(self.dropped) == 1 else 's'} dropped")
        return ", ".join(parts) or None


def _short_hash(rows: Iterable[Sequence[Any]]) -> str:
    text = json.dumps([list(row) for row in rows], default=str, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# What it saw the minute before.


def read_state(paths: Paths) -> dict[str, Any]:
    """What the last look saw. Empty before the first, or if the file can't be read: the next look
    then takes what it sees as the start, and asks for no news run."""
    try:
        found = json.loads(paths.request_runs_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write_state(paths: Paths, state: dict[str, Any]) -> None:
    file = paths.writable(paths.request_runs_file)
    write_whole(file, json.dumps(state, indent=1, sort_keys=True) + "\n")


# The scored runs.


def _cutoff_files(paths: Paths, settings: Settings, cutoff: datetime, game_id: str, now: datetime) -> (
    list[str] | None
):  # fmt: skip
    """The archive files the pulls planned for a cutoff saved: the report, the lineups, the referees
    and the odds snapshot of that minute, for the game or for the whole day. None while one of
    those pulls is still to be tried."""
    rules = settings.collectors.daily
    plan = plans.read_plan(paths, planner.collecting_day(cutoff, rules))
    if plan is None:
        return []
    at_cutoff = [
        pull
        for pull in plan.pulls
        if pull.timed and pull.slot_at == cutoff and pull.game_id in (None, game_id)
    ]
    if not at_cutoff:
        return []
    attempts = plans.read_attempts(paths, plan.day)
    saved: list[str] = []
    for pull in at_cutoff:
        tries = attempts.get(pull.pull_id, []) if pull.pull_id else []
        if not planner.judge(paths, pull, tries, rules, now).status.final:
            return None
        # A try keeps its file's path below the archive, and the manifest below the data folder.
        saved.extend(path_in_manifest(paths, one.path) for one in tries if one.result == "saved" and one.path)
    return saved


def _ready(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    settings: Settings,
    cutoff: datetime,
    game_id: str,
    now: datetime,
) -> bool:
    """Whether a scored run can start: the files pulled for its cutoff are read, or it has waited
    as long as it may."""
    if now >= cutoff + timedelta(minutes=settings.jobs.runs.start_within_minutes):
        return True
    files = _cutoff_files(paths, settings, cutoff, game_id, now)
    if files is None:
        return False
    if not files:
        return True
    (read,) = db.execute(queries.FILES_READ, [files]).fetchone() or (0,)
    return int(read) == len(set(files))


def _ask_for_scored(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    settings: Settings,
    games: Sequence[Game],
    since: datetime,
    now: datetime,
) -> list[Request]:
    """Ask for each scored run whose cutoff has come and whose files are read. A cutoff from before
    ``since``, the first minute this job ever ran, is not asked for: a new setup doesn't begin with
    a day of runs it was never there to make."""
    earliest = min((game.tip_at for game in games), default=now) - timedelta(days=1)
    have = {
        (str(game), str(kind), asked_for.astimezone(EASTERN).date())
        for game, kind, asked_for in db.execute(queries.SCORED_REQUESTS_SINCE, [earliest]).fetchall()
    }
    asked: list[Request] = []
    for game in games:
        for kind in queue.SCORED:
            cutoff = runs.cutoff_of(kind, game.game_date, game.tip_at)
            # By the day too: a postponed game has the first day's requests, and its own runs to come.
            if (
                cutoff > now
                or cutoff < since
                or (game.game_id, kind, cutoff.astimezone(EASTERN).date()) in have
            ):
                continue
            if not _ready(db, paths, settings, cutoff, game.game_id, now):
                continue
            request = queue.enqueue_scored(db, game.game_id, kind, cutoff, now, now)
            if request is not None:
                asked.append(request)
    return asked


# The news.


def _seen(db: duckdb.DuckDBPyConnection, games: Sequence[Game]) -> dict[str, dict[str, str]]:
    """What each game depends on that can change through the day, as a short hash of each kind."""
    ids = [game.game_id for game in games]
    rows: dict[str, dict[str, list[Sequence[Any]]]] = {
        game.game_id: {kind: [] for kind in _WATCHED} for game in games
    }
    for kind, statement in (
        (queue.INJURY_REPORT, queries.INJURY_LISTINGS),
        (queue.LINEUPS, queries.POSTED_LINEUPS),
        (queue.REFEREES, queries.POSTED_REFEREES),
    ):
        for game_id, *rest in db.execute(statement, [ids]).fetchall() if ids else []:
            rows[str(game_id)][kind].append(rest)
    for game in games:
        rows[game.game_id][queue.SCHEDULE].append([game.tip_at.isoformat()])
    return {
        game_id: {kind: _short_hash(found) for kind, found in kinds.items()}
        for game_id, kinds in rows.items()
    }


def update_finished(paths: Paths, day: date) -> datetime | None:
    """When the morning update of a day last finished, if it has. A person may run it again later on, as
    after a file that was corrected."""
    done = [
        run.finished_at
        for run in run_log.read(paths, since=day)
        if run.job_name == UPDATE_JOB and run.target == day and run.status == "success" and run.finished_at
    ]
    return max(done) if done else None


def _ask_for_news(
    db: duckdb.DuckDBPyConnection,
    settings: Settings,
    games: Sequence[Game],
    state: dict[str, Any],
    updated_at: datetime | None,
    now: datetime,
) -> list[Request]:
    """Ask for a news run of each game that changed, and bring ``state`` up to date. ``updated_at`` is
    when the day's morning update last finished."""
    reasons: dict[str, str] = {}
    ids = [game.game_id for game in games]

    # A game seen for the first time has nothing to have changed from.
    before: dict[str, dict[str, str]] = state.get("games") or {}
    seen = _seen(db, games)
    for game_id, kinds in seen.items():
        was = before.get(game_id)
        changed = [kind for kind in _WATCHED if was is not None and was.get(kind) != kinds[kind]]
        if changed:
            reasons[game_id] = changed[0]
    state["games"] = seen

    # A new model made active: every game still to tip that was run with the one before is run with
    # it. A game not yet run waits for its morning run, so the Monday check at 6 AM starts no runs
    # before the day's first cutoff.
    models = _short_hash(db.execute(queries.ACTIVE_MODELS).fetchall())
    if state.get("models") not in (None, models) and ids:
        for (game_id,) in db.execute(queries.GAMES_RUN, [ids]).fetchall():
            reasons[str(game_id)] = queue.MODEL_VERSION
    state["models"] = models

    # The morning update finished after a game was run in its day: that run read features from
    # before last night's games. By the time it finished, so that one run again by hand counts too.
    if updated_at is not None and state.get("updated") != updated_at.isoformat():
        state["updated"] = updated_at.isoformat()
        day = planner.collecting_day(now, settings.collectors.daily)
        start = planner.day_start(day, settings.collectors.daily)
        late = db.execute(queries.GAMES_RUN_BETWEEN, [ids, start, updated_at]).fetchall() if ids else []
        for (game_id,) in late:
            reasons.setdefault(str(game_id), queue.FEATURES)

    return [queue.enqueue_news(db, game_id, reasons[game_id], now) for game_id in ids if game_id in reasons]


def request(paths: Paths, settings: Settings, now: datetime) -> Requested:
    """One minute's look: tidy the queue, ask for the scored runs that are due and the news runs
    that are owed, and write the queue down."""
    rules = settings.jobs.runs
    state = read_state(paths)
    since = datetime.fromisoformat(state["since"]) if state.get("since") else now
    state["since"] = since.isoformat()
    updated_at = update_finished(paths, planner.collecting_day(now, settings.collectors.daily))
    with visit(paths) as db:
        dropped = queue.drop_for_games_gone(db, now)
        found = db.execute(queries.GAMES_IN_VIEW, [now, now + timedelta(days=rules.news_days)]).fetchall()
        games = [Game(str(game_id), game_date, tip_at) for game_id, game_date, tip_at in found]
        scored = _ask_for_scored(db, paths, settings, games, since, now)
        # After the asking, so that a run asked for too late, as after a sleep, is missed in the
        # same visit and the run lane never takes it.
        missed = queue.expire_late_scored(db, now, timedelta(minutes=rules.late_after_minutes))
        scored = [one for one in scored if one.request_id not in {late.request_id for late in missed}]
        news = _ask_for_news(db, settings, games, state, updated_at, now)
        queue.write_summary(paths, queue.summary(db, now))
    write_state(paths, state)
    return Requested(tuple(scored), tuple(news), tuple(missed), tuple(dropped))
