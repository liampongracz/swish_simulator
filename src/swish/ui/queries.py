"""Every query of the pages, and the only SQL in the UI.

Each is a plain function that takes an open connection and gives back rows, and none of them writes.
The pages call them through ``swish.ui.data``, which decides how long to wait for the database and how
long an answer is kept. Streamlit isn't used here, so the queries are tested without it, and a page can
be made again without touching them.

A function named for a page, such as ``health_page``, asks for everything the page shows in one visit.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, NamedTuple

import duckdb

from swish.common import first_name_first, runs
from swish.overrides import ActiveOverride, InForceOverride, for_game, in_force
from swish.simulator.record import PRELIMINARY

# The Health page (build step U1).


@dataclass(frozen=True)
class HealthCheck:
    """One item of a day's health summary."""

    check_date: date
    item: str
    # ok, warn or fail.
    status: str
    message: str | None
    # The counts and figures behind the status.
    value: Any
    computed_at: datetime


@dataclass(frozen=True)
class OpenAlert:
    """A problem that is open. Its message says what is wrong and what to do next."""

    alert_id: int
    # now went to the phone, morning waits for the morning message, and log is only written down.
    level: str
    message: str
    job_name: str | None
    target: str | None
    opened_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True)
class JobRun:
    """One try at a job by a lane."""

    run_id: int
    job_name: str
    lane: str
    target: str | None
    due_at: datetime | None
    attempt: int
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    # running, success, partial, failed, skipped or timed_out.
    status: str
    rows_written: int | None
    message: str | None
    code_commit: str | None


@dataclass(frozen=True)
class QueuedRun:
    """One request for a run of a game."""

    request_id: int
    game_id: str
    # Such as BOS at NYK, and None for a game the schedule no longer has.
    game: str | None
    tip_at: datetime | None
    kind: str
    reason: str | None
    due_at: datetime
    requested_at: datetime
    requested_by: str
    # waiting, running, done, skipped, replaced, missed or failed.
    status: str
    run_id: str | None
    finished_at: datetime | None
    message: str | None


@dataclass(frozen=True)
class HeldGame:
    """A game whose newest load stopped at a step."""

    game_id: str
    game_date: date | None
    game: str | None
    step: str
    message: str | None
    started_at: datetime
    # Each check that didn't pass: its name, and what differed.
    failed_checks: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class UnmatchedName:
    """A name on the injury report or in the prop odds that no player was found for."""

    source: str
    # As the source prints it, and first name first as the seed file has it.
    printed: str
    name: str
    # The nearest player, who is never used until a person says so.
    suggested_id: int | None
    suggested_name: str | None


@dataclass(frozen=True)
class PullCount:
    """One source's pulls of one day that came to the same end."""

    source: str
    # pending, done, unchanged, failed, missed or unavailable.
    status: str
    pulls: int
    credits_used: int
    # What the last of them said went wrong, if any did.
    last_error: str | None


@dataclass(frozen=True)
class HealthPage:
    """Everything the Health page reads from the database."""

    checks: list[HealthCheck]
    alerts: list[OpenAlert]
    jobs: list[JobRun]
    queue: list[QueuedRun]
    held: list[HeldGame]
    names: list[UnmatchedName]
    pulls: list[PullCount]


def _parsed(value: Any) -> Any:
    """A JSON column's value. DuckDB gives the text."""
    return json.loads(value) if isinstance(value, str) else value


# The teams of a game as BOS at NYK, for a statement that has joined the game as ``game``.
_GAME = "away.abbreviation || ' at ' || home.abbreviation"
_TEAMS = """
    LEFT JOIN ref.teams AS home ON home.team_id = game.home_team_id
    LEFT JOIN ref.teams AS away ON away.team_id = game.away_team_id
"""

_HEALTH_CHECKS = """
    SELECT check_date, item, status, message, value, computed_at
    FROM ops.health_checks
    WHERE check_date = (SELECT max(check_date) FROM ops.health_checks WHERE check_date <= ?)
    ORDER BY CASE status WHEN 'fail' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, item
"""


def health_checks(db: duckdb.DuckDBPyConnection, check_date: date) -> list[HealthCheck]:
    """The day's health summary, what isn't ok first. Before the morning chain has made the day's, it is
    the newest one before it."""
    return [
        HealthCheck(day, item, status, message, _parsed(value), computed_at)
        for day, item, status, message, value, computed_at in db.execute(
            _HEALTH_CHECKS, [check_date]
        ).fetchall()
    ]


_OPEN_ALERTS = """
    SELECT alert_id, level, message, job_name, target, opened_at, sent_at
    FROM ops.alerts
    WHERE closed_at IS NULL
    ORDER BY CASE level WHEN 'now' THEN 0 WHEN 'morning' THEN 1 ELSE 2 END, opened_at, alert_id
"""


def open_alerts(db: duckdb.DuckDBPyConnection) -> list[OpenAlert]:
    """The problems that are open now: those that went to the phone, then those for the morning. When
    each was last seen is left out, since the database is only told when something else changes."""
    return [OpenAlert(*row) for row in db.execute(_OPEN_ALERTS).fetchall()]


_JOB_RUNS = """
    SELECT run_id, job_name, lane, target, due_at, attempt, trigger, started_at, finished_at, status,
           rows_written, message, code_commit
    FROM ops.job_runs
    WHERE started_at >= ? AND started_at < ?
    ORDER BY started_at DESC, run_id DESC
"""


def todays_job_runs(db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime) -> list[JobRun]:
    """The job runs that started on an Eastern day, newest first."""
    return [JobRun(*row) for row in db.execute(_JOB_RUNS, [day_start, day_end]).fetchall()]


_RUN_QUEUE = f"""
    SELECT request.request_id, request.game_id, {_GAME}, game.tip_at, request.kind, request.reason,
           request.due_at, request.requested_at, request.requested_by, request.status, request.run_id,
           request.finished_at, request.message
    FROM ops.run_requests AS request
    LEFT JOIN core.games AS game USING (game_id)
    {_TEAMS}
    WHERE request.status IN ('waiting', 'running')
       OR (coalesce(request.finished_at, request.requested_at) >= $1
           AND coalesce(request.finished_at, request.requested_at) < $2)
    ORDER BY CASE request.status WHEN 'running' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END,
             CASE WHEN request.status = 'waiting' THEN request.due_at END,
             request.finished_at DESC, request.request_id DESC
"""


def run_queue_status(
    db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime
) -> list[QueuedRun]:
    """What the run queue is on now, what waits in the order it is due, and how the day's other requests
    ended, the last first."""
    return [QueuedRun(*row) for row in db.execute(_RUN_QUEUE, [day_start, day_end]).fetchall()]


_HELD_GAMES = f"""
    SELECT load.game_id, game.game_date, {_GAME}, load.held_at_step, load.message, load.started_at,
           load.checks
    FROM ops.game_loads AS load
    LEFT JOIN core.games AS game USING (game_id)
    {_TEAMS}
    QUALIFY row_number() OVER (PARTITION BY load.game_id ORDER BY load.load_id DESC) = 1
        AND load.held_at_step IS NOT NULL
    ORDER BY game.game_date DESC, load.game_id
"""


def held_games(db: duckdb.DuckDBPyConnection) -> list[HeldGame]:
    """Every game whose newest load stopped at a step, with the checks that didn't pass."""
    return [
        HeldGame(
            game_id,
            game_date,
            game,
            step,
            message,
            started_at,
            tuple((str(one["check"]), one.get("detail")) for one in _parsed(checks) if not one["ok"]),
        )
        for game_id, game_date, game, step, message, started_at, checks in db.execute(_HELD_GAMES).fetchall()
    ]


# A name that means one player on one team and another elsewhere has no player here either, but it is
# matched: match_method is then shared. The names that wait for a person have no method.
_UNMATCHED_NAMES = """
    SELECT name.source, name.source_id, player.player_id, player.full_name
    FROM ref.id_map AS name
    LEFT JOIN ref.players AS player ON player.player_id = try_cast(name.suggested_nba_id AS INTEGER)
    WHERE name.entity_type = 'player' AND name.nba_id IS NULL AND name.match_method IS NULL
    ORDER BY name.source, name.source_id
"""


def unmatched_names(db: duckdb.DuckDBPyConnection) -> list[UnmatchedName]:
    """The names that wait for a person to match them, each with the nearest player. The injury report
    prints the last name first, and the seed file has the first name first."""
    return [
        UnmatchedName(
            source,
            printed,
            first_name_first(printed) if source == "nba_injury" else printed,
            suggested_id,
            suggested_name,
        )
        for source, printed, suggested_id, suggested_name in db.execute(_UNMATCHED_NAMES).fetchall()
    ]


_PULLS = """
    SELECT source, status, count(*), coalesce(sum(credits_used), 0)::BIGINT,
           max_by(last_error, coalesce(finished_at, due_at)) FILTER (WHERE last_error IS NOT NULL)
    FROM ops.pulls
    WHERE due_at >= ? AND due_at < ?
    GROUP BY source, status
    ORDER BY source, status
"""


def pulls_summary(db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime) -> list[PullCount]:
    """The pulls that were due on an Eastern day, counted by source and how they ended."""
    return [PullCount(*row) for row in db.execute(_PULLS, [day_start, day_end]).fetchall()]


def health_page(
    db: duckdb.DuckDBPyConnection, day: date, day_start: datetime, day_end: datetime
) -> HealthPage:
    """Everything the Health page reads for a day, in one visit."""
    return HealthPage(
        checks=health_checks(db, day),
        alerts=open_alerts(db),
        jobs=todays_job_runs(db, day_start, day_end),
        queue=run_queue_status(db, day_start, day_end),
        held=held_games(db),
        names=unmatched_names(db),
        pulls=pulls_summary(db, day_start, day_end),
    )


# The day's games and their bets, which the Slate page shows (build step U2).

NEWEST = "newest"
# What the switch at the top of the Slate page shows: each game's newest live run, or its newest of one
# of the three scored cutoffs.
RUN_MODES = (NEWEST, *runs.RUNS)
# The status of a bet the pricer found worth its price.
FLAGGED = "flagged"


@dataclass(frozen=True)
class DayGame:
    """A game on the schedule."""

    game_id: str
    # Such as BOS at NYK.
    game: str
    tip_at: datetime | None
    status: str


@dataclass(frozen=True)
class SlateGame:
    """One game of a day: the run shown for it beside the market, and the news."""

    game_id: str
    game: str
    home: str
    away: str
    game_date: date
    tip_at: datetime | None
    # One of the game_status codes, such as scheduled.
    status: str
    home_score: int | None
    away_score: int | None
    # The newest run of the kind asked for that passed its checks, and None before there is one.
    run_id: str | None
    run_at: datetime | None
    cutoff_label: str | None
    # What the run read that was out of date, each with why.
    stale_inputs: dict[str, str]
    # When a run after it failed its checks, if one did. Its numbers aren't shown.
    failed_at: datetime | None
    # The home team's line, the total and the home team's chance, by the run and by the market. The
    # market is the odds the run's bets are read at, and the newest odds for a game with no run.
    model_spread: float | None
    model_total: float | None
    model_win: float | None
    market_spread: float | None
    market_total: float | None
    market_win: float | None
    flagged: int
    # The most a flagged bet is expected to earn on one unit staked, by the blend.
    best_ev: float | None
    players_out: int
    players_doubtful: int
    players_questionable: int
    overrides_in_force: int
    starters_confirmed: bool
    referees_posted: bool


@dataclass(frozen=True)
class SlateStatus:
    """How new what the page rests on is."""

    games: int
    odds_at: datetime | None
    injury_report_at: datetime | None


@dataclass(frozen=True)
class PricedBet:
    """One side of one line, as the pricer stored it for a run against a snapshot."""

    run_id: str
    game_id: str
    game: str
    home: str
    away: str
    tip_at: datetime | None
    snapshot_id: int
    snapshot_at: datetime
    market_key: str
    # game or player.
    scope: str
    stat_name: str | None
    collect_group: str
    market: str
    player_id: int | None
    player: str | None
    # home, away, over, under, yes or no.
    outcome: str
    line: float | None
    # At the market's line: the model's chance, the market's with the margin taken out, the gap between
    # them, and the blend of the two.
    model_prob: float
    market_prob: float
    edge: float
    blend_prob: float | None
    # The bettable book with the best price, and the same at its line.
    book_key: str | None
    book: str | None
    best_line: float | None
    best_price: float | None
    best_model_prob: float | None
    best_blend_prob: float | None
    prob_se: float | None
    ev: float | None
    blend_ev: float | None
    is_off_market: bool
    # One of the edge_status codes, such as flagged.
    status: str
    n_books: int | None

    @property
    def is_alternate(self) -> bool:
        """Whether its line is one of a ladder of them, each a market of its own."""
        return self.collect_group == "props_alternate"

    @property
    def key(self) -> tuple[str, int, str, int | None, str, float | None]:
        """What tells it from every other bet."""
        return self.run_id, self.snapshot_id, self.market_key, self.player_id, self.outcome, self.line


@dataclass(frozen=True)
class ListingChange:
    """A player whose place on the injury report changed. A status is None where he wasn't listed."""

    player: str
    was: str | None
    now: str | None


@dataclass(frozen=True)
class Change:
    """Something that caused a run, or a scored run's time coming, and what became of it."""

    request: QueuedRun
    # What the injury report changed, for a run it caused.
    listings: tuple[ListingChange, ...]


@dataclass(frozen=True)
class SlatePage:
    """Everything the Slate page reads."""

    status: SlateStatus
    games: list[SlateGame]
    flagged: list[PricedBet]
    # What each bettable book posts for those, as ``books_posting`` gives it.
    posted: "Posted"
    changes: list[Change]
    # How far the live part of the edge confirmation test is.
    test: "LiveTests"


_GAMES_ON = f"""
    SELECT game.game_id, {_GAME}, game.tip_at, game.status
    FROM core.games AS game
    {_TEAMS}
    WHERE game.game_date = ?
    ORDER BY game.tip_at, game.game_id
"""


def games_on(db: duckdb.DuckDBPyConnection, day: date) -> list[DayGame]:
    """The games of a day, the first to tip first."""
    return [DayGame(*row) for row in db.execute(_GAMES_ON, [day]).fetchall()]


# The snapshot each run of ``shown`` is read at, by market: the newest it was priced against that a flag
# can stand on. A run is priced against its game's close too, once the game has started, and against
# the odds of its cutoff, but both for scoring alone. Those are read only where there is nothing else.
_PRICED = """
    priced AS (
        SELECT run_id, market_key, snapshot_id
        FROM (
            SELECT edges.run_id, edges.market_key, edges.snapshot_id,
                bool_and(edges.status = 'scoring_only') AS for_scoring
            FROM output.market_edges AS edges
            WHERE edges.run_id IN (SELECT run_id FROM shown)
            GROUP BY edges.run_id, edges.market_key, edges.snapshot_id
        )
        JOIN market.odds_snapshots AS snapshots USING (snapshot_id)
        QUALIFY row_number() OVER (
            PARTITION BY run_id, market_key
            ORDER BY for_scoring, snapshots.snapshot_at DESC, snapshot_id DESC
        ) = 1
    )
"""

# The runs of a day's games that the switch shows, for a statement given the day as $day and the scored
# cutoff as $label, which is empty for the newest. ``shown`` is the newest that passed its checks and
# ``newest`` the newest of all.
_SHOWN_RUNS = f"""
    made AS (
        SELECT made.*
        FROM output.projection_runs AS made
        JOIN core.games AS game USING (game_id)
        WHERE game.game_date = $day AND made.run_type = 'live'
            AND ($label IS NULL OR made.cutoff_label = $label)
    ),
    shown AS (
        SELECT *
        FROM made
        WHERE checks_passed
        QUALIFY row_number() OVER (PARTITION BY game_id ORDER BY run_at DESC, run_id DESC) = 1
    ),
    newest AS (
        SELECT game_id, run_at, checks_passed
        FROM made
        QUALIFY row_number() OVER (PARTITION BY game_id ORDER BY run_at DESC, run_id DESC) = 1
    ),
    {_PRICED.strip()}
"""

# The market's line and chance are those of the first side, home or over. The starters are confirmed
# when both teams have posted five, and only what was posted before the tip counts.
_SLATE_GAMES = f"""
    WITH {_SHOWN_RUNS},
    fair AS (
        SELECT
            shown.game_id,
            any_value(stored.mean) FILTER (WHERE stored.stat_name = 'fair_spread') AS spread,
            any_value(stored.mean) FILTER (WHERE stored.stat_name = 'fair_total') AS total,
            any_value(stored.mean) FILTER (WHERE stored.stat_name = 'win') AS win
        FROM shown
        JOIN core.games AS game USING (game_id)
        JOIN output.projections AS stored USING (run_id)
        WHERE stored.period = 'full_game' AND (
            (stored.entity_type = 'game' AND stored.stat_name IN ('fair_spread', 'fair_total'))
            OR (
                stored.entity_type = 'team' AND stored.stat_name = 'win'
                AND stored.entity_id = CAST(game.home_team_id AS VARCHAR)
            )
        )
        GROUP BY shown.game_id
    ),
    posted AS (
        SELECT snapshots.game_id, lines.market_key, lines.line, lines.market_prob
        FROM market.consensus AS lines
        JOIN market.odds_snapshots AS snapshots USING (snapshot_id)
        JOIN core.games AS game USING (game_id)
        LEFT JOIN shown ON shown.game_id = snapshots.game_id
        LEFT JOIN priced ON priced.run_id = shown.run_id AND priced.market_key = lines.market_key
        WHERE game.game_date = $day
            AND lines.market_key IN ('spreads', 'totals', 'h2h') AND lines.outcome IN ('home', 'over')
            AND (priced.snapshot_id IS NULL OR priced.snapshot_id = snapshots.snapshot_id)
        QUALIFY row_number() OVER (
            PARTITION BY snapshots.game_id, lines.market_key
            ORDER BY snapshots.snapshot_at DESC, snapshots.snapshot_id DESC
        ) = 1
    ),
    market_lines AS (
        SELECT
            game_id,
            any_value(line) FILTER (WHERE market_key = 'spreads') AS spread,
            any_value(line) FILTER (WHERE market_key = 'totals') AS total,
            any_value(market_prob) FILTER (WHERE market_key = 'h2h') AS win
        FROM posted
        GROUP BY game_id
    ),
    flags AS (
        SELECT edges.run_id, count(*) AS flagged, max(coalesce(edges.blend_ev, edges.ev)) AS best_ev
        FROM output.market_edges AS edges
        JOIN priced USING (run_id, market_key, snapshot_id)
        WHERE edges.status = 'flagged' AND edges.run_id IN (SELECT run_id FROM shown)
        GROUP BY edges.run_id
    ),
    fives AS (
        SELECT lineups.game_id, lineups.team_id
        FROM pregame.lineups AS lineups
        JOIN core.games AS game USING (game_id)
        WHERE game.game_date = $day AND lineups.lineup_type = 'confirmed' AND lineups.known_at < game.tip_at
        GROUP BY lineups.game_id, lineups.team_id, lineups.known_at
        HAVING count(*) FILTER (WHERE lineups.is_starter) >= 5
        QUALIFY row_number() OVER (
            PARTITION BY lineups.game_id, lineups.team_id ORDER BY lineups.known_at DESC
        ) = 1
    ),
    confirmed AS (
        SELECT game_id FROM fives GROUP BY game_id HAVING count(*) = 2
    ),
    crews AS (
        SELECT DISTINCT referees.game_id
        FROM pregame.referee_assignments AS referees
        JOIN core.games AS game USING (game_id)
        WHERE game.game_date = $day AND NOT referees.is_backfill AND referees.known_at < game.tip_at
    )
    SELECT
        game.game_id, game.away_abbreviation || ' at ' || game.home_abbreviation, game.home_abbreviation,
        game.away_abbreviation, game.game_date, game.tip_at, game.status, game.home_score, game.away_score,
        shown.run_id, shown.run_at, shown.cutoff_label, shown.stale_inputs,
        CASE WHEN NOT newest.checks_passed THEN newest.run_at END,
        fair.spread, fair.total, fair.win, market_lines.spread, market_lines.total, market_lines.win,
        coalesce(flags.flagged, 0), flags.best_ev,
        game.players_out, game.players_doubtful, game.players_questionable, game.overrides_in_force,
        confirmed.game_id IS NOT NULL, crews.game_id IS NOT NULL
    FROM api.slate_games AS game
    LEFT JOIN shown ON shown.game_id = game.game_id
    LEFT JOIN newest ON newest.game_id = game.game_id
    LEFT JOIN fair ON fair.game_id = game.game_id
    LEFT JOIN market_lines ON market_lines.game_id = game.game_id
    LEFT JOIN flags ON flags.run_id = shown.run_id
    LEFT JOIN confirmed ON confirmed.game_id = game.game_id
    LEFT JOIN crews ON crews.game_id = game.game_id
    WHERE game.game_date = $day
    ORDER BY game.tip_at, game.game_id
"""


def _label(run_mode: str) -> str | None:
    """The scored cutoff a run mode shows, and None for the newest run whatever it is."""
    if run_mode not in RUN_MODES:
        raise ValueError(f"There is no {run_mode} run to show. There are {', '.join(RUN_MODES)}.")
    return None if run_mode == NEWEST else run_mode


def slate_games(db: duckdb.DuckDBPyConnection, day: date, run_mode: str = NEWEST) -> list[SlateGame]:
    """A day's games, the first to tip first, each with the newest run of the kind asked for that passed
    its checks, beside the market it was last priced against."""
    found = db.execute(_SLATE_GAMES, {"day": day, "label": _label(run_mode)}).fetchall()
    return [SlateGame(*(*row[:12], _parsed(row[12]) or {}, *row[13:])) for row in found]


_SLATE_STATUS = """
    WITH games AS (
        SELECT game_id FROM core.games WHERE game_date = ?
    )
    SELECT
        (SELECT count(*) FROM games),
        (SELECT max(snapshot_at) FROM market.odds_snapshots WHERE game_id IN (FROM games)),
        (SELECT max(report_at) FROM pregame.injury_reports WHERE game_id IN (FROM games))
"""


def slate_status_line(db: duckdb.DuckDBPyConnection, day: date) -> SlateStatus:
    """How many games a day has, and when its newest odds and its newest injury report are from."""
    games, odds_at, report_at = db.execute(_SLATE_STATUS, [day]).fetchone() or (0, None, None)
    return SlateStatus(games, odds_at, report_at)


# A bet as a page shows it, from api.run_edges as ``bet``, in the order of PricedBet's fields.
_BET = f"""
    bet.run_id, bet.game_id, {_GAME}, home.abbreviation, away.abbreviation, game.tip_at,
    bet.snapshot_id, bet.snapshot_at, bet.market_key, bet.scope, bet.stat_name, bet.collect_group,
    bet.market_description, bet.player_id, bet.player_name, bet.outcome, bet.line,
    bet.model_prob, bet.market_prob, bet.edge, bet.blend_prob,
    bet.best_book_key, bet.best_book_name, bet.best_line, bet.best_price_decimal, bet.best_model_prob,
    bet.best_blend_prob, bet.prob_se, bet.ev, bet.blend_ev, bet.is_off_market, bet.status, bet.n_books
"""

# The best first. The blend decides a flag, and rows from before it was kept have the model's alone.
_BEST_FIRST = """
    coalesce(bet.blend_ev, bet.ev) DESC NULLS LAST, bet.game_id, bet.market_key, bet.player_id, bet.outcome,
    bet.line
"""

# $statuses is the ones asked for, or empty for all of them.
_DAYS_BETS = f"""
    WITH {_SHOWN_RUNS}
    SELECT {_BET}
    FROM api.run_edges AS bet
    JOIN priced ON priced.run_id = bet.run_id AND priced.market_key = bet.market_key
        AND priced.snapshot_id = bet.snapshot_id
    JOIN core.games AS game ON game.game_id = bet.game_id
    {_TEAMS}
    WHERE len(CAST($statuses AS VARCHAR[])) = 0 OR list_contains(CAST($statuses AS VARCHAR[]), bet.status)
    ORDER BY {_BEST_FIRST}
"""


def edges_for_day(
    db: duckdb.DuckDBPyConnection, day: date, run_mode: str = NEWEST, statuses: Sequence[str] = ()
) -> list[PricedBet]:
    """Every bet priced for a day's games by the runs the switch shows, or those of some statuses, the
    most expected profit first. Each run is read at the newest odds a flag of its can stand on."""
    asked = {"day": day, "label": _label(run_mode), "statuses": list(statuses)}
    return [PricedBet(*row) for row in db.execute(_DAYS_BETS, asked).fetchall()]


_CHANGES = f"""
    SELECT request.request_id, request.game_id, {_GAME}, game.tip_at, request.kind, request.reason,
           request.due_at, request.requested_at, request.requested_by, request.status, request.run_id,
           request.finished_at, request.message
    FROM ops.run_requests AS request
    LEFT JOIN core.games AS game USING (game_id)
    {_TEAMS}
    WHERE request.kind <> 'what_if' AND request.requested_at >= ? AND request.requested_at < ?
    ORDER BY request.requested_at DESC, request.request_id DESC
"""

# What the injury report said of each player of a game when it caused a run, beside what the report
# before it said. Every report lists all the games of its day, so a player who was taken off is found
# by his absence. The day's first report has none before it and gives nothing.
_LISTING_CHANGES = """
    WITH asked AS (
        SELECT request.request_id, request.game_id, request.requested_at, game.game_date
        FROM ops.run_requests AS request
        JOIN core.games AS game USING (game_id)
        WHERE request.reason = 'injury_report' AND request.requested_at >= ? AND request.requested_at < ?
    ),
    printed AS (
        SELECT DISTINCT game.game_date, reports.report_at
        FROM pregame.injury_reports AS reports
        JOIN core.games AS game USING (game_id)
        WHERE game.game_date IN (SELECT game_date FROM asked)
    ),
    last_two AS (
        SELECT
            asked.request_id, asked.game_id, printed.report_at,
            row_number() OVER (PARTITION BY asked.request_id ORDER BY printed.report_at DESC) AS place
        FROM asked
        JOIN printed ON printed.game_date = asked.game_date AND printed.report_at <= asked.requested_at
        QUALIFY place <= 2
    ),
    said AS (
        SELECT last_two.request_id, last_two.place, reports.player_name_raw, reports.status
        FROM last_two
        JOIN pregame.injury_reports AS reports USING (game_id, report_at)
        WHERE reports.status <> 'not_submitted'
    )
    SELECT
        request_id, player_name_raw,
        any_value(status) FILTER (WHERE place = 2) AS was,
        any_value(status) FILTER (WHERE place = 1) AS now
    FROM said
    WHERE request_id IN (SELECT request_id FROM last_two WHERE place = 2)
    GROUP BY request_id, player_name_raw
    HAVING was IS DISTINCT FROM now
    ORDER BY request_id, player_name_raw
"""


def todays_changes(db: duckdb.DuckDBPyConnection, day_start: datetime, day_end: datetime) -> list[Change]:
    """What caused a run on an Eastern day and what became of it, the last first: each scored run as its
    time came, and each change in the news, with the players the injury report changed."""
    listings: dict[int, list[ListingChange]] = {}
    for request_id, printed, was, now in db.execute(_LISTING_CHANGES, [day_start, day_end]).fetchall():
        listings.setdefault(request_id, []).append(ListingChange(first_name_first(printed), was, now))
    requests = [QueuedRun(*row) for row in db.execute(_CHANGES, [day_start, day_end]).fetchall()]
    return [Change(one, tuple(listings.get(one.request_id, ()))) for one in requests]


def slate_page(
    db: duckdb.DuckDBPyConnection,
    day: date,
    run_mode: str,
    day_start: datetime,
    day_end: datetime,
    live_test_from: date | None = None,
) -> SlatePage:
    """Everything the Slate page reads for a day, in one visit."""
    return SlatePage(
        status=slate_status_line(db, day),
        games=slate_games(db, day, run_mode),
        flagged=edges_for_day(db, day, run_mode, (FLAGGED,)),
        posted=books_posting(db, day, run_mode, (FLAGGED,)),
        changes=todays_changes(db, day_start, day_end),
        test=edge_confirmation_progress(db, live_test_from),
    )


# One game in depth, which the Game page shows (build step U2).


@dataclass(frozen=True)
class GameHeader:
    """A game with its teams, where it is played, how rested the teams are and who referees it."""

    game_id: str
    game: str
    game_date: date
    tip_at: datetime | None
    status: str
    home_team_id: int
    home: str
    home_name: str
    away_team_id: int
    away: str
    away_name: str
    home_score: int | None
    away_score: int | None
    venue: str | None
    city: str | None
    is_neutral_site: bool
    home_rest_days: int | None
    home_is_back_to_back: bool | None
    away_rest_days: int | None
    away_is_back_to_back: bool | None
    # Each referee's name, the crew chief first.
    referees: tuple[str, ...]
    # The last request for a run that a change in the news or a person made.
    last_request: QueuedRun | None


@dataclass(frozen=True)
class GameRun:
    """One run of a game, as its record has it."""

    run_id: str
    # live, what_if, shadow or backtest.
    run_type: str
    # morning, afternoon or pre_tip, and None for a run between them.
    cutoff_label: str | None
    # Why it was asked for, such as lineups, for a run the news made.
    reason: str | None
    cutoff_at: datetime
    run_at: datetime
    stage: str
    n_sims: int
    seed: int
    checks_passed: bool
    # Each check and what it found: a count of what is wrong, or a figure.
    checks: dict[str, Any]
    stale_inputs: dict[str, str]
    model_versions: dict[str, str]
    feature_set_id: str
    override_ids: tuple[int, ...]
    # The run a shadow or a what-if run repeats.
    base_run_id: str | None
    # The folder of its simulated games, below the data folder. None once they have been dropped.
    sims_path: str | None
    runtime_seconds: float
    code_commit: str | None

    @property
    def is_pickable(self) -> bool:
        """Whether the run picker offers it. A shadow run is never shown as a projection, a backtest's run
        belongs to the backtest, and the first look of a what-if run gives way to the whole of it, but the
        address can name any of them."""
        return self.run_type == "live" or (self.run_type == "what_if" and not self.is_first_look)

    @property
    def is_first_look(self) -> bool:
        """Whether it is the first games of a what-if run, shown while the rest were played."""
        return self.checks.get(PRELIMINARY) is True


@dataclass(frozen=True)
class StatSummary:
    """One statistic over a run's simulated games. A chance has a mean alone."""

    mean: float
    sd: float | None
    p10: float | None
    p25: float | None
    p50: float | None
    p75: float | None
    p90: float | None
    is_bimodal: bool


@dataclass(frozen=True)
class GameMarkets:
    """A run's view of the spread, the total and the winner, and the bets on them."""

    # The game's own statistics over the run: margin, total, fair_spread, fair_total and the rest.
    projected: dict[str, StatSummary]
    # Each team's chance to win, by its ID.
    win: dict[int, float]
    bets: list[PricedBet]


@dataclass(frozen=True)
class OddsPoint:
    """The market's reading of one game market in one snapshot, from the home or the over side."""

    snapshot_at: datetime
    # One of the snapshot_label codes, such as closing.
    label: str
    # spreads, totals or h2h.
    market_key: str
    line: float | None
    market_prob: float
    n_books: int


@dataclass(frozen=True)
class PlayerNews:
    """What was known of one player's chance of playing at a moment, beside what a run made of it."""

    team_id: int
    # None for a name on the injury report that no player was found for.
    player_id: int | None
    player: str
    # out, doubtful, questionable, probable or available, and None for a player not on the report.
    status: str | None
    reason: str | None
    # expected or confirmed, once a lineup that names him is posted.
    lineup: str | None
    is_starter: bool | None
    is_active: bool | None
    # The share of the run's simulated games he took the floor in, and his minutes in those.
    p_plays: float | None
    minutes: float | None


@dataclass(frozen=True)
class Availability:
    """Both rosters and the overrides, as they stood at a moment."""

    as_of: datetime
    injury_report_at: datetime | None
    # The teams that hadn't filed by that report.
    not_submitted: tuple[int, ...]
    players: list[PlayerNews]
    overrides: list[ActiveOverride]


@dataclass(frozen=True)
class PlayerLine:
    """One player's line of the simulated box score."""

    player_id: int
    player: str
    # None for a player on neither roster at the run's cutoff.
    team_id: int | None
    p_plays: float | None
    # Each statistic over the games he took the floor in, by its name in output.projections.
    stats: dict[str, StatSummary]
    # The bets on him, by the statistic, the market's own line before the alternate ones.
    bets: dict[str, list[PricedBet]]


@dataclass(frozen=True)
class Draft:
    """One change a what-if run tries."""

    override_id: int
    player_id: int
    player: str
    override_type: str
    value: float | None
    # Whether it is still to be saved or dropped.
    is_open: bool


@dataclass(frozen=True)
class WhatIf:
    """A what-if run that was asked for, with the changes it tries."""

    request_id: int
    # waiting, running, done, skipped or failed.
    status: str
    requested_at: datetime
    message: str | None
    # The run it is compared with.
    base_run_id: str
    # Its first look while the request runs, then the whole of it. None before either.
    run_id: str | None
    # None are left a week later, when old drafts are deleted.
    drafts: tuple[Draft, ...]

    @property
    def is_open(self) -> bool:
        """Whether its changes are still to be saved or dropped."""
        return bool(self.drafts) and all(draft.is_open for draft in self.drafts)


@dataclass(frozen=True)
class WhatIfStanding:
    """How a what-if request stands this moment, which the page that waits for it looks at."""

    status: str
    run_id: str | None
    # The runs the run lane is on besides, each by its kind and its game.
    others_running: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class RunFigures:
    """What one run made of the game and of its players."""

    markets: GameMarkets
    box_score: list[PlayerLine]


@dataclass(frozen=True)
class ChangedBet:
    """A bet that a what-if run and the run it is compared with judge differently at the same odds."""

    # The bet as the what-if run has it.
    bet: PricedBet
    # What the other run made of it.
    was: str
    was_model_prob: float


@dataclass(frozen=True)
class Comparison:
    """A what-if run beside the run it is compared with."""

    tried: RunFigures
    base: RunFigures
    changed_bets: list[ChangedBet]


@dataclass(frozen=True)
class GameView:
    """One game and one of its runs, with everything the page shows of them."""

    header: GameHeader
    runs: list[GameRun]
    # The run shown: the one asked for, or the newest live run that passed its checks.
    run: GameRun | None
    markets: GameMarkets | None
    odds: list[OddsPoint]
    availability: Availability
    box_score: list[PlayerLine]
    # The what-if runs that were asked for, the newest first.
    what_ifs: list[WhatIf]


@dataclass(frozen=True)
class GamePage:
    """Everything the Game page reads."""

    # The day's games, to pick from.
    games: list[DayGame]
    # None for a day with no games, and for a game that isn't there.
    view: GameView | None


_GAME_HEADER = f"""
    SELECT
        game.game_id, {_GAME}, game.game_date, game.tip_at, game.status, game.home_team_id,
        home.abbreviation, home.city || ' ' || home.name, game.away_team_id, away.abbreviation,
        away.city || ' ' || away.name, scores.home_score, scores.away_score, game.venue_name,
        game.venue_city, game.is_neutral_site, game.home_rest_days, game.home_is_back_to_back,
        game.away_rest_days, game.away_is_back_to_back
    FROM api.game_context AS game
    JOIN core.games AS scores USING (game_id)
    {_TEAMS}
    WHERE game.game_id = ?
"""

_REFEREES = """
    SELECT official_name_raw
    FROM pregame.referee_assignments
    WHERE game_id = $1 AND known_at = (
        SELECT max(known_at) FROM pregame.referee_assignments WHERE game_id = $1
    )
    ORDER BY CASE role WHEN 'crew_chief' THEN 0 WHEN 'referee' THEN 1 WHEN 'umpire' THEN 2 ELSE 3 END,
        official_name_raw
"""

_LAST_REQUEST = f"""
    SELECT request.request_id, request.game_id, {_GAME}, game.tip_at, request.kind, request.reason,
           request.due_at, request.requested_at, request.requested_by, request.status, request.run_id,
           request.finished_at, request.message
    FROM ops.run_requests AS request
    JOIN core.games AS game USING (game_id)
    {_TEAMS}
    WHERE request.game_id = ? AND request.kind = 'news'
    ORDER BY request.request_id DESC
    LIMIT 1
"""

_GAME_RUNS = """
    SELECT
        runs.run_id, runs.run_type, runs.cutoff_label, request.reason, runs.cutoff_at, runs.run_at,
        runs.stage, runs.n_sims, runs.seed, runs.checks_passed, runs.checks, runs.stale_inputs,
        runs.model_versions, runs.feature_set_id, runs.override_ids, runs.base_run_id, runs.sims_path,
        runs.runtime_seconds, runs.code_commit
    FROM output.projection_runs AS runs
    LEFT JOIN ops.run_requests AS request ON request.request_id = runs.request_id
    WHERE runs.game_id = ?
    ORDER BY runs.run_at DESC, runs.run_id DESC
"""


def _run(row: Sequence[Any]) -> GameRun:
    checks, stale_inputs, model_versions = (_parsed(value) or {} for value in row[10:13])
    feature_set_id, override_ids, *rest = row[13:]
    found = (checks, stale_inputs, model_versions, feature_set_id, tuple(override_ids or ()))
    return GameRun(*(*row[:10], *found, *rest))


def game_header_and_runs(
    db: duckdb.DuckDBPyConnection, game_id: str
) -> tuple[GameHeader, list[GameRun]] | None:
    """A game and every run made of it, the newest first. None where there is no such game."""
    found = db.execute(_GAME_HEADER, [game_id]).fetchone()
    if found is None:
        return None
    referees = tuple(str(name) for (name,) in db.execute(_REFEREES, [game_id]).fetchall())
    request = db.execute(_LAST_REQUEST, [game_id]).fetchone()
    header = GameHeader(*(*found, referees, None if request is None else QueuedRun(*request)))
    return header, [_run(row) for row in db.execute(_GAME_RUNS, [game_id]).fetchall()]


_PROJECTED = """
    SELECT entity_type, entity_id, stat_name, p_plays, mean, sd, p10, p25, p50, p75, p90, is_bimodal
    FROM output.projections
    WHERE run_id = ? AND period = 'full_game' AND entity_type IN (SELECT unnest(?))
"""

# A run's bets on the game or on its players. A market's own line comes before its alternate lines.
_RUNS_BETS = f"""
    WITH shown AS (SELECT CAST($run AS VARCHAR) AS run_id),
    {_PRICED.strip()}
    SELECT {_BET}
    FROM api.run_edges AS bet
    JOIN priced ON priced.run_id = bet.run_id AND priced.market_key = bet.market_key
        AND priced.snapshot_id = bet.snapshot_id
    JOIN core.games AS game ON game.game_id = bet.game_id
    {_TEAMS}
    WHERE bet.run_id = $run AND bet.scope = $scope
    ORDER BY bet.collect_group DESC,
        CASE bet.market_key WHEN 'spreads' THEN 0 WHEN 'totals' THEN 1 ELSE 2 END, bet.market_key,
        bet.player_id, CASE WHEN bet.scope = 'player' THEN bet.line END,
        CASE WHEN bet.outcome IN ('home', 'over', 'yes') THEN 0 ELSE 1 END
"""


def game_markets(db: duckdb.DuckDBPyConnection, run_id: str) -> GameMarkets:
    """A run's margin, total and chances to win, with its fair lines, and every bet on the game."""
    projected: dict[str, StatSummary] = {}
    win: dict[int, float] = {}
    for kind, entity, stat, _plays, *summary in db.execute(_PROJECTED, [run_id, ["game", "team"]]).fetchall():
        if kind == "game":
            projected[stat] = StatSummary(*summary)
        elif stat == "win":
            win[int(entity)] = summary[0]
    bets = [PricedBet(*row) for row in db.execute(_RUNS_BETS, {"run": run_id, "scope": "game"}).fetchall()]
    return GameMarkets(projected, win, bets)


_ODDS_TIMELINE = """
    SELECT snapshots.snapshot_at, snapshots.snapshot_label, lines.market_key, lines.line,
           lines.market_prob, lines.n_books
    FROM market.odds_snapshots AS snapshots
    JOIN market.consensus AS lines USING (snapshot_id)
    WHERE snapshots.game_id = ? AND lines.market_key IN ('spreads', 'totals', 'h2h')
        AND lines.outcome IN ('home', 'over')
    ORDER BY snapshots.snapshot_at, snapshots.snapshot_id, lines.market_key
"""


def game_odds_timeline(db: duckdb.DuckDBPyConnection, game_id: str) -> list[OddsPoint]:
    """The market's spread, total and moneyline in every snapshot of a game, the first first."""
    return [OddsPoint(*row) for row in db.execute(_ODDS_TIMELINE, [game_id]).fetchall()]


# The moment a game's news is read at: the one given, or now, or just before the tip of a game that has
# tipped. api.slate_games counts the news at the same one.
_MOMENT = """
    SELECT coalesce(
        CAST($2 AS TIMESTAMPTZ),
        least(
            (SELECT tip_at FROM core.games WHERE game_id = $1) - INTERVAL 1 MICROSECOND, current_timestamp
        )
    )
"""

_NEWS_AT = """
    WITH asked AS (
        SELECT game_id, game_date, home_team_id, away_team_id, CAST($at AS TIMESTAMPTZ) AS at
        FROM core.games
        WHERE game_id = $game
    ),
    printed AS (
        SELECT max(reports.report_at) AS report_at
        FROM asked
        JOIN core.games AS same_day ON same_day.game_date = asked.game_date
        JOIN pregame.injury_reports AS reports
            ON reports.game_id = same_day.game_id AND reports.report_at <= asked.at
    )
"""

_REPORT_AT = f"{_NEWS_AT} SELECT report_at FROM printed"

# Everyone on either roster at the moment, and everyone the newest report lists for the game, so a name
# with no player yet and a player signed too late for the roster are here too.
_AVAILABILITY = f"""
    {_NEWS_AT},
    rostered AS (
        SELECT DISTINCT rosters.player_id, rosters.team_id
        FROM asked
        JOIN ref.rosters AS rosters
            ON rosters.team_id IN (asked.home_team_id, asked.away_team_id)
            AND rosters.known_at <= asked.at
            AND (rosters.end_known_at IS NULL OR rosters.end_known_at > asked.at)
    ),
    listed AS (
        SELECT reports.player_id, reports.player_name_raw, reports.team_id, reports.status, reports.reason
        FROM asked
        CROSS JOIN printed
        JOIN pregame.injury_reports AS reports
            ON reports.game_id = asked.game_id AND reports.report_at = printed.report_at
    ),
    posted AS (
        SELECT lineups.player_id, lineups.lineup_type, lineups.is_starter, lineups.is_active
        FROM asked
        JOIN pregame.lineups AS lineups
            ON lineups.game_id = asked.game_id AND lineups.known_at <= asked.at
        WHERE lineups.lineup_type <> 'actual' AND NOT lineups.is_backfill
        QUALIFY rank() OVER (PARTITION BY lineups.team_id ORDER BY lineups.known_at DESC) = 1
    ),
    played AS (
        SELECT CAST(entity_id AS INTEGER) AS player_id, p_plays, mean AS minutes
        FROM output.projections
        WHERE run_id = $run AND entity_type = 'player' AND stat_name = 'minutes' AND period = 'full_game'
    )
    SELECT
        coalesce(rostered.team_id, listed.team_id) AS of_team,
        coalesce(rostered.player_id, listed.player_id) AS found_id,
        players.full_name, listed.player_name_raw, listed.status, listed.reason,
        posted.lineup_type, posted.is_starter, posted.is_active, played.p_plays, played.minutes
    FROM rostered
    FULL JOIN listed ON listed.player_id = rostered.player_id
    LEFT JOIN ref.players AS players ON players.player_id = coalesce(rostered.player_id, listed.player_id)
    LEFT JOIN posted ON posted.player_id = coalesce(rostered.player_id, listed.player_id)
    LEFT JOIN played ON played.player_id = coalesce(rostered.player_id, listed.player_id)
    ORDER BY of_team, played.p_plays * played.minutes DESC NULLS LAST, players.full_name,
        listed.player_name_raw
"""


def game_availability(
    db: duckdb.DuckDBPyConnection, game_id: str, cutoff_at: datetime | None = None, run_id: str | None = None
) -> Availability:
    """Both teams' players with what the injury report, the posted lineups and the overrides said at a
    cutoff, and the chance of playing a run gave each. With no cutoff it is as things stand now, or as
    they stood just before the tip of a game that has tipped."""
    [(at,)] = db.execute(_MOMENT, [game_id, cutoff_at]).fetchall()
    [(report_at,)] = db.execute(_REPORT_AT, {"game": game_id, "at": at}).fetchall()
    players: list[PlayerNews] = []
    not_submitted: list[int] = []
    asked = {"game": game_id, "at": at, "run": run_id}
    for team_id, player_id, name, printed, status, *rest in db.execute(_AVAILABILITY, asked).fetchall():
        if status == "not_submitted":
            not_submitted.append(team_id)
            continue
        said = name or (first_name_first(printed) if printed else f"Player {player_id}")
        players.append(PlayerNews(team_id, player_id, said, status, *rest))
    return Availability(at, report_at, tuple(not_submitted), players, for_game(db, game_id, at))


# The players a run has a projection for, each with the team he was on at its cutoff.
_BOX_SCORE_PLAYERS = """
    SELECT DISTINCT CAST(stored.entity_id AS INTEGER) AS player_id, players.full_name, rosters.team_id
    FROM output.projections AS stored
    JOIN output.projection_runs AS runs USING (run_id)
    JOIN core.games AS game USING (game_id)
    LEFT JOIN ref.players AS players ON players.player_id = CAST(stored.entity_id AS INTEGER)
    LEFT JOIN ref.rosters AS rosters
        ON rosters.player_id = CAST(stored.entity_id AS INTEGER)
        AND rosters.team_id IN (game.home_team_id, game.away_team_id)
        AND rosters.known_at <= runs.cutoff_at
        AND (rosters.end_known_at IS NULL OR rosters.end_known_at > runs.cutoff_at)
    WHERE stored.run_id = ? AND stored.entity_type = 'player' AND stored.stat_name = 'minutes'
        AND stored.period = 'full_game'
"""


def game_player_box_score(db: duckdb.DuckDBPyConnection, run_id: str) -> list[PlayerLine]:
    """Each player's average line over the simulated games he took the floor in, with the percentiles,
    his chance of playing and the bets on him, the most minutes first."""
    stats: dict[int, dict[str, StatSummary]] = {}
    plays: dict[int, float | None] = {}
    for _kind, entity, stat, p_plays, *summary in db.execute(_PROJECTED, [run_id, ["player"]]).fetchall():
        stats.setdefault(int(entity), {})[stat] = StatSummary(*summary)
        plays[int(entity)] = p_plays
    bets: dict[int, dict[str, list[PricedBet]]] = {}
    for row in db.execute(_RUNS_BETS, {"run": run_id, "scope": "player"}).fetchall():
        bet = PricedBet(*row)
        if bet.player_id is not None and bet.stat_name is not None:
            bets.setdefault(bet.player_id, {}).setdefault(bet.stat_name, []).append(bet)
    lines = [
        PlayerLine(
            player_id,
            name or f"Player {player_id}",
            team_id,
            plays[player_id],
            stats[player_id],
            bets.get(player_id, {}),
        )
        for player_id, name, team_id in db.execute(_BOX_SCORE_PLAYERS, [run_id]).fetchall()
    ]
    return sorted(lines, key=lambda one: (-one.stats["minutes"].mean, one.player))


_WHAT_IFS = """
    SELECT request_id, status, requested_at, message, base_run_id, run_id
    FROM ops.run_requests
    WHERE game_id = ? AND kind = 'what_if'
    ORDER BY request_id DESC
"""

_DRAFTS_TRIED = """
    WITH tried AS (
        SELECT request_id, unnest(override_ids) AS override_id
        FROM ops.run_requests
        WHERE game_id = ? AND kind = 'what_if'
    )
    SELECT
        tried.request_id, drafts.override_id, drafts.player_id,
        coalesce(players.full_name, 'Player ' || drafts.player_id), drafts.override_type, drafts.value,
        drafts.is_active
    FROM tried
    JOIN model.overrides AS drafts USING (override_id)
    LEFT JOIN ref.players AS players USING (player_id)
    WHERE drafts.is_draft
    ORDER BY drafts.override_id
"""


def what_ifs_of(db: duckdb.DuckDBPyConnection, game_id: str) -> list[WhatIf]:
    """The what-if runs that were asked for of a game, the newest first, with the changes each tries."""
    drafts: dict[int, list[Draft]] = {}
    for request_id, *draft in db.execute(_DRAFTS_TRIED, [game_id]).fetchall():
        drafts.setdefault(request_id, []).append(Draft(*draft))
    asked = db.execute(_WHAT_IFS, [game_id]).fetchall()
    return [WhatIf(*(*row, tuple(drafts.get(row[0], ())))) for row in asked]


_STANDING = "SELECT status, run_id FROM ops.run_requests WHERE request_id = ?"

_RUNNING_BESIDES = f"""
    SELECT request.kind, {_GAME}
    FROM ops.run_requests AS request
    LEFT JOIN core.games AS game USING (game_id)
    {_TEAMS}
    WHERE request.status = 'running' AND request.request_id <> ?
    ORDER BY request.request_id
"""


def what_if_standing(db: duckdb.DuckDBPyConnection, request_id: int) -> WhatIfStanding | None:
    """How a what-if request stands, and what the run lane is on besides. None where there is no such
    request."""
    found = db.execute(_STANDING, [request_id]).fetchone()
    if found is None:
        return None
    others = db.execute(_RUNNING_BESIDES, [request_id]).fetchall()
    return WhatIfStanding(found[0], found[1], tuple((str(kind), str(game)) for kind, game in others))


# The bets a run judges otherwise than the run it is compared with, at the odds both were priced against.
_CHANGED_BETS = f"""
    WITH shown AS (SELECT CAST($run AS VARCHAR) AS run_id),
    {_PRICED.strip()}
    SELECT {_BET}, before.status, before.model_prob
    FROM api.run_edges AS bet
    JOIN priced ON priced.run_id = bet.run_id AND priced.market_key = bet.market_key
        AND priced.snapshot_id = bet.snapshot_id
    JOIN output.market_edges AS before
        ON before.run_id = $base AND before.snapshot_id = bet.snapshot_id
        AND before.market_key = bet.market_key AND before.outcome = bet.outcome
        AND before.player_id IS NOT DISTINCT FROM bet.player_id
        AND before.line IS NOT DISTINCT FROM bet.line
    JOIN core.games AS game ON game.game_id = bet.game_id
    {_TEAMS}
    WHERE bet.run_id = $run AND bet.status <> before.status
    ORDER BY 'flagged' NOT IN (bet.status, before.status), {_BEST_FIRST}
"""


def what_if_comparison(db: duckdb.DuckDBPyConnection, run_id: str, base_run_id: str) -> Comparison:
    """A what-if run beside the run it is compared with: both runs' figures, and the bets whose status is
    another. A bet that is flagged in one of them comes first."""
    changed = db.execute(_CHANGED_BETS, {"run": run_id, "base": base_run_id}).fetchall()
    tried, base = (
        RunFigures(game_markets(db, one), game_player_box_score(db, one)) for one in (run_id, base_run_id)
    )
    return Comparison(tried, base, [ChangedBet(PricedBet(*row[:-2]), row[-2], row[-1]) for row in changed])


def _run_to_show(made: list[GameRun], run_id: str | None) -> GameRun | None:
    """The run a page shows: the one asked for, or the newest live run that passed its checks."""
    asked = [run for run in made if run.run_id == run_id]
    passing = [run for run in made if run.run_type == "live" and run.checks_passed]
    return next(iter(asked or passing), None)


def game_view(db: duckdb.DuckDBPyConnection, game_id: str, run_id: str | None = None) -> GameView | None:
    """A game and one of its runs, the newest that passed its checks unless another is named. None where
    there is no such game.

    The news is as it stands now beside the newest run, and as it stood at its cutoff beside any other,
    so an old run is shown with what it knew.
    """
    found = game_header_and_runs(db, game_id)
    if found is None:
        return None
    header, made = found
    run, newest = _run_to_show(made, run_id), _run_to_show(made, None)
    cutoff_at = None if run is None or run == newest else run.cutoff_at
    return GameView(
        header=header,
        runs=made,
        run=run,
        markets=None if run is None else game_markets(db, run.run_id),
        odds=game_odds_timeline(db, game_id),
        availability=game_availability(db, game_id, cutoff_at, None if run is None else run.run_id),
        box_score=[] if run is None else game_player_box_score(db, run.run_id),
        what_ifs=what_ifs_of(db, game_id),
    )


def game_page(db: duckdb.DuckDBPyConnection, day: date, game_id: str | None, run_id: str | None) -> GamePage:
    """Everything the Game page reads, in one visit: a day's games, and the one asked for, which may be of
    another day. With none asked for it is the day's first game still to be played, or its first."""
    games = games_on(db, day)
    if game_id is None:
        coming = [game for game in games if game.status == "scheduled"]
        game_id = next((game.game_id for game in coming or games), None)
    return GamePage(games, None if game_id is None else game_view(db, game_id, run_id))


# The overrides, which the Overrides page shows (build step U3).


@dataclass(frozen=True)
class EntryGame:
    """A game an override can still be entered for."""

    game_id: str
    game: str
    tip_at: datetime
    away_team_id: int
    home_team_id: int


@dataclass(frozen=True)
class EntryPlayer:
    """A player on a roster now, who an override can be about."""

    player_id: int
    player: str
    team_id: int
    team: str


@dataclass(frozen=True)
class EntryChoices:
    """What the entry form offers: the games still to come, soonest first, and who is on each team."""

    games: list[EntryGame]
    players: list[EntryPlayer]
    # Each team's abbreviation.
    teams: dict[int, str]


@dataclass(frozen=True)
class Projected:
    """What one run made of an override's player and of the game. A player who took the floor in no
    simulated game has none of his own."""

    run_id: str
    p_plays: float | None
    minutes: float | None
    points: float | None
    margin: float | None
    total: float | None


@dataclass(frozen=True)
class PairedRuns:
    """A scored run with an override in it, beside the same run made without it."""

    game: str
    cutoff_label: str
    cutoff_at: datetime
    with_overrides: Projected
    without: Projected


@dataclass(frozen=True)
class PastOverride:
    """An override that was entered, whether or not it still stands."""

    override_id: int
    player: str | None
    team: str | None
    # The game it was for, or None for one until a date.
    game: str | None
    override_type: str
    value: float | None
    value_text: str | None
    reason: str
    source: str
    entered_at: datetime
    expires_at: datetime
    withdrawn_at: datetime | None
    # Its newest scored run that has a shadow run beside it.
    paired: PairedRuns | None


@dataclass(frozen=True)
class StoredScore:
    """One row of output.backtest_scores: a segment's metric, what it is of and, where it has one, the
    middle 90 percent of it over resamples of the game dates."""

    segment: str
    metric: str
    value: float
    n: int
    low: float | None
    high: float | None


@dataclass(frozen=True)
class RepeatedOverride:
    """A player or a team the same kind of override has been entered for again and again."""

    who: str
    # The player's team now, or None for a team's own.
    team: str | None
    override_type: str
    times: int
    first_at: datetime
    last_at: datetime
    # What the newest one said, and why.
    value: float | None
    value_text: str | None
    reason: str


@dataclass(frozen=True)
class OverridesPage:
    """Everything the Overrides page reads."""

    in_force: list[InForceOverride]
    # The overrides that apply now to each coming game that has any, by the game.
    standing: dict[str, list[ActiveOverride]]
    choices: EntryChoices
    recent: list[PastOverride]
    # How many overrides have been scored with and without, of the 30 a score needs.
    scored: int
    # What the overrides gained by their type and their source, as the morning's scoring has it.
    scores: list[StoredScore]
    repeats: list[RepeatedOverride]


def overrides_in_force_view(db: duckdb.DuckDBPyConnection, now: datetime) -> list[InForceOverride]:
    """The overrides in force, as ``swish.overrides`` reads them."""
    return in_force(db, now)


_ENTRY_GAMES = f"""
    SELECT game.game_id, {_GAME}, game.tip_at, game.away_team_id, game.home_team_id
    FROM core.games AS game
    {_TEAMS}
    WHERE game.status = 'scheduled' AND game.tip_at > ?
    ORDER BY game.tip_at, game.game_id
"""

# The team a player is on is the one swish.overrides takes for him.
_ENTRY_PLAYERS = """
    SELECT rosters.player_id, players.full_name, rosters.team_id, teams.abbreviation
    FROM ref.rosters AS rosters
    JOIN ref.players AS players USING (player_id)
    JOIN ref.teams AS teams ON teams.team_id = rosters.team_id
    WHERE rosters.known_at <= $1 AND (rosters.end_known_at IS NULL OR rosters.end_known_at > $1)
    QUALIFY row_number() OVER (
        PARTITION BY rosters.player_id ORDER BY rosters.known_at DESC, rosters.team_id
    ) = 1
    ORDER BY players.full_name, rosters.player_id
"""


def scheduled_games_and_rosters(db: duckdb.DuckDBPyConnection, now: datetime) -> EntryChoices:
    """What an override can be entered for: the games that haven't tipped and the players on a roster."""
    return EntryChoices(
        games=[EntryGame(*row) for row in db.execute(_ENTRY_GAMES, [now]).fetchall()],
        players=[EntryPlayer(*row) for row in db.execute(_ENTRY_PLAYERS, [now]).fetchall()],
        teams=dict(db.execute("SELECT team_id, abbreviation FROM ref.teams").fetchall()),
    )


# Each scored run that applied an override and has a shadow run that passed its checks beside it, as
# swish.backtest.pairs takes them.
_PAIRED = """
    SELECT
        live.run_id, live.game_id, live.cutoff_label, live.cutoff_at, live.override_ids,
        live.stale_inputs, shadow.run_id AS shadow_id
    FROM output.projection_runs AS live
    JOIN output.projection_runs AS shadow ON shadow.base_run_id = live.run_id
    WHERE live.run_type = 'live' AND live.checks_passed AND live.cutoff_label IS NOT NULL
        AND len(live.override_ids) > 0 AND shadow.run_type = 'shadow' AND shadow.checks_passed
    QUALIFY row_number() OVER (
        PARTITION BY live.run_id ORDER BY shadow.run_at DESC, shadow.run_id DESC
    ) = 1
"""


def _projected(run: str) -> str:
    """The columns of ``Projected`` for one side of a pair, whose figures are joined as ``{run}_player``
    and ``{run}_game``."""
    return (
        f"{run}_player.p_plays, {run}_player.minutes, {run}_player.points, {run}_game.margin, "
        f"{run}_game.total"
    )


_RECENT_OVERRIDES = f"""
    WITH recent AS (
        SELECT * FROM model.overrides WHERE NOT is_draft ORDER BY entered_at DESC, override_id DESC LIMIT ?
    ),
    paired AS ({_PAIRED}),
    newest AS (
        SELECT recent.override_id, recent.player_id, paired.*
        FROM recent
        JOIN paired ON list_contains(paired.override_ids, recent.override_id)
        QUALIFY row_number() OVER (
            PARTITION BY recent.override_id ORDER BY paired.cutoff_at DESC, paired.run_id DESC
        ) = 1
    ),
    figures AS (
        SELECT
            run_id, entity_type, entity_id,
            any_value(p_plays) AS p_plays,
            any_value(mean) FILTER (WHERE stat_name = 'minutes') AS minutes,
            any_value(mean) FILTER (WHERE stat_name = 'points') AS points,
            any_value(mean) FILTER (WHERE stat_name = 'margin') AS margin,
            any_value(mean) FILTER (WHERE stat_name = 'total') AS total
        FROM output.projections
        WHERE run_id IN (SELECT run_id FROM newest UNION ALL SELECT shadow_id FROM newest)
            AND period = 'full_game' AND entity_type IN ('player', 'game')
            AND stat_name IN ('minutes', 'points', 'margin', 'total')
        GROUP BY run_id, entity_type, entity_id
    ),
    of_game AS (
        SELECT game.game_id, {_GAME} AS game
        FROM core.games AS game
        {_TEAMS}
        WHERE game.game_id IN (SELECT game_id FROM recent UNION ALL SELECT game_id FROM newest)
    )
    SELECT
        recent.override_id, players.full_name, teams.abbreviation, named.game, recent.override_type,
        recent.value, recent.value_text, recent.reason, recent.source, recent.entered_at, recent.expires_at,
        recent.withdrawn_at,
        played.game, newest.cutoff_label, newest.cutoff_at,
        newest.run_id, {_projected("live")},
        newest.shadow_id, {_projected("shadow")}
    FROM recent
    LEFT JOIN ref.players AS players ON players.player_id = recent.player_id
    LEFT JOIN ref.teams AS teams ON teams.team_id = recent.team_id
    LEFT JOIN of_game AS named ON named.game_id = recent.game_id
    LEFT JOIN newest ON newest.override_id = recent.override_id
    LEFT JOIN of_game AS played ON played.game_id = newest.game_id
    LEFT JOIN figures AS live_player ON live_player.run_id = newest.run_id
        AND live_player.entity_type = 'player' AND live_player.entity_id = CAST(newest.player_id AS VARCHAR)
    LEFT JOIN figures AS live_game ON live_game.run_id = newest.run_id AND live_game.entity_type = 'game'
    LEFT JOIN figures AS shadow_player ON shadow_player.run_id = newest.shadow_id
        AND shadow_player.entity_type = 'player'
        AND shadow_player.entity_id = CAST(newest.player_id AS VARCHAR)
    LEFT JOIN figures AS shadow_game ON shadow_game.run_id = newest.shadow_id
        AND shadow_game.entity_type = 'game'
    ORDER BY recent.entered_at DESC, recent.override_id DESC
"""

# The overrides that both ways of running a game have been scored for: the game is over, the run's
# inputs were up to date and the lineups file hadn't overtaken the override by its cutoff.
_SCORED_OVERRIDES = f"""
    WITH paired AS ({_PAIRED})
    SELECT count(DISTINCT stood.override_id)
    FROM paired
    JOIN core.games AS game USING (game_id),
    LATERAL (SELECT * FROM api.overrides_asof(paired.game_id, paired.cutoff_at)) AS stood
    WHERE game.status = 'final' AND coalesce(len(json_keys(paired.stale_inputs)), 0) = 0
        AND list_contains(paired.override_ids, stood.override_id) AND NOT stood.is_overtaken
"""


def recent_overrides_and_shadow_deltas(
    db: duckdb.DuckDBPyConnection, limit: int = 50
) -> tuple[list[PastOverride], int]:
    """The overrides entered last, the newest first, each with what its newest scored run projected with
    it and without it, and how many overrides have been scored both ways so far."""
    found = []
    for row in db.execute(_RECENT_OVERRIDES, [limit]).fetchall():
        said, (game, label, cutoff_at), live, shadow = row[:12], row[12:15], row[15:21], row[21:]
        paired = None
        if live[0] is not None:
            paired = PairedRuns(game, label, cutoff_at, Projected(*live), Projected(*shadow))
        found.append(PastOverride(*(*said, paired)))
    ((scored,),) = db.execute(_SCORED_OVERRIDES).fetchall()
    return found, int(scored)


# What swish.backtest.pairs writes of the overrides of every live day so far: all of them, by type and by
# source.
_OVERRIDE_SCORES = """
    SELECT segment, metric, value, n, ci_low, ci_high
    FROM output.backtest_scores
    WHERE backtest_run_id = 'live' AND regexp_matches(segment, '^override(_type|_source)?=')
    ORDER BY segment, metric
"""

# An entry that was withdrawn, or replaced by another for the same game, isn't counted: it was a slip or a
# change of mind and not another night of the same.
_REPEATS = """
    SELECT
        coalesce(any_value(players.full_name), any_value(teams.abbreviation), 'nobody'),
        any_value(own.abbreviation), saved.override_type, count(*), min(saved.entered_at),
        max(saved.entered_at), arg_max(saved.value, saved.entered_at),
        arg_max(saved.value_text, saved.entered_at), arg_max(saved.reason, saved.entered_at)
    FROM model.overrides AS saved
    LEFT JOIN ref.players AS players ON players.player_id = saved.player_id
    LEFT JOIN ref.teams AS teams ON teams.team_id = saved.team_id
    LEFT JOIN (
        SELECT player_id, team_id
        FROM ref.rosters
        WHERE end_known_at IS NULL
        QUALIFY row_number() OVER (PARTITION BY player_id ORDER BY known_at DESC, team_id) = 1
    ) AS rosters ON rosters.player_id = saved.player_id
    LEFT JOIN ref.teams AS own ON own.team_id = rosters.team_id
    WHERE NOT saved.is_draft AND saved.withdrawn_at IS NULL
    GROUP BY saved.player_id, saved.team_id, saved.override_type
    HAVING count(*) >= ?
    ORDER BY count(*) DESC, max(saved.entered_at) DESC, saved.player_id, saved.team_id, saved.override_type
"""


def override_scores(db: duckdb.DuckDBPyConnection) -> list[StoredScore]:
    """What the overrides of every live day so far gained: how many there are, how often the run with them
    was closer to what happened, and by how much."""
    return [StoredScore(*row) for row in db.execute(_OVERRIDE_SCORES).fetchall()]


def repeated_overrides(db: duckdb.DuckDBPyConnection, least: int) -> list[RepeatedOverride]:
    """The players and teams the same kind of override has been saved for ``least`` times or more, the
    most often first: what a model feature might take over."""
    return [RepeatedOverride(*row) for row in db.execute(_REPEATS, [least]).fetchall()]


def overrides_page(db: duckdb.DuckDBPyConnection, now: datetime, repeats_from: int) -> OverridesPage:
    """Everything the Overrides page reads, in one visit."""
    standing = overrides_in_force_view(db, now)
    covered = {game.game_id for one in standing for game in one.games}
    recent, scored = recent_overrides_and_shadow_deltas(db)
    return OverridesPage(
        in_force=standing,
        standing={game_id: for_game(db, game_id, now) for game_id in sorted(covered)},
        choices=scheduled_games_and_rosters(db, now),
        recent=recent,
        scored=scored,
        scores=override_scores(db),
        repeats=repeated_overrides(db, repeats_from),
    )


# Every priced bet of a day, which the Edges page shows (build step U4).


@dataclass(frozen=True)
class Book:
    """A sportsbook whose odds are collected."""

    book_key: str
    name: str
    is_bettable: bool
    is_sharp: bool


@dataclass(frozen=True)
class BookPrice:
    """The line and the price one book posts for a side."""

    book_key: str
    book: str
    line: float | None
    price: float


# What each bettable book posts for some bets, by the bet's key, the easiest line first and then the best
# price.
type Posted = dict[tuple[Any, ...], tuple[BookPrice, ...]]


@dataclass(frozen=True)
class BookQuote:
    """The same in full, as one row of the comparison of every book."""

    book_key: str
    book: str
    line: float | None
    price: float
    price_american: int | None
    # When the book last changed it, by the odds feed.
    updated_at: datetime | None
    is_bettable: bool
    is_sharp: bool


@dataclass(frozen=True)
class LiveTest:
    """How far the live part of the edge confirmation test is: the closing line value of the flagged bets
    so far, those of standard props, which the test is of, or all of them."""

    # The flagged bets that have a close to be set against, and the dates they are of.
    bets: int
    dates: int
    clv: float | None
    clv_low: float | None
    clv_high: float | None
    # The share of resamples of the dates with a closing line value above zero, from two dates on.
    above_zero: float | None
    # The profit on one unit a bet.
    roi: float | None
    # The model's average edge over the break-even.
    model_edge: float | None


@dataclass(frozen=True)
class LiveTests:
    """The live part of the test on the flagged props, which it is read on, and on every flagged bet."""

    props: LiveTest | None
    every: LiveTest | None
    # The last day that has been scored.
    through: date | None


@dataclass(frozen=True)
class EdgesPage:
    """Everything the Edges page reads for a day."""

    bets: list[PricedBet]
    posted: Posted
    games: list[DayGame]
    books: list[Book]
    # What each status means, in the pricer's order.
    statuses: dict[str, str]
    test: LiveTests


# The easiest line to win at first, and the best price among those at the same line: the lowest line for
# an over, and the highest for an under, or for a team with the points.
_EASIEST_FIRST = """
    CASE WHEN {quote}.outcome = 'over' THEN {quote}.line ELSE -{quote}.line END NULLS FIRST,
    {quote}.price_decimal DESC, {quote}.book_key
"""

# The quotes are the largest table there is, and lie in the order they came in. So the snapshots a day's
# runs are priced against are found first, and only that stretch of the table is read.
_PRICED_AGAINST = f"""
    WITH {_SHOWN_RUNS}
    SELECT min(snapshot_id), max(snapshot_id) FROM priced
"""

# Each alternate line is a market of its own, so a book is looked up at that line alone.
_POSTED = f"""
    WITH {_SHOWN_RUNS},
    bets AS (
        SELECT edges.run_id, edges.snapshot_id, edges.market_key, edges.player_id, edges.outcome, edges.line,
            markets.collect_group = 'props_alternate' AS is_alternate
        FROM output.market_edges AS edges
        JOIN priced USING (run_id, market_key, snapshot_id)
        JOIN market.markets AS markets USING (market_key)
        WHERE len(CAST($statuses AS VARCHAR[])) = 0
            OR list_contains(CAST($statuses AS VARCHAR[]), edges.status)
    )
    SELECT
        bets.run_id, bets.snapshot_id, bets.market_key, bets.player_id, bets.outcome, bets.line,
        quote.book_key, coalesce(quote.book_name, quote.book_key), quote.line, quote.price_decimal
    FROM bets
    JOIN api.snapshot_quotes AS quote
        ON quote.snapshot_id = bets.snapshot_id AND quote.market_key = bets.market_key
        AND quote.player_id IS NOT DISTINCT FROM bets.player_id AND quote.outcome = bets.outcome
        AND (NOT bets.is_alternate OR quote.line = bets.line)
    WHERE quote.is_bettable AND quote.snapshot_id BETWEEN $first AND $last
    ORDER BY {_EASIEST_FIRST.format(quote="quote")}
"""


def books_posting(
    db: duckdb.DuckDBPyConnection, day: date, run_mode: str = NEWEST, statuses: Sequence[str] = ()
) -> Posted:
    """What each bettable book posts for the bets that ``edges_for_day`` gives for the same asking, in the
    snapshot each was priced against."""
    runs = {"day": day, "label": _label(run_mode)}
    [(first, last)] = db.execute(_PRICED_AGAINST, runs).fetchall()
    if first is None:
        return {}
    asked = {**runs, "statuses": list(statuses), "first": first, "last": last}
    found: dict[tuple[Any, ...], list[BookPrice]] = {}
    for row in db.execute(_POSTED, asked).fetchall():
        found.setdefault(row[:6], []).append(BookPrice(*row[6:]))
    return {key: tuple(prices) for key, prices in found.items()}


_QUOTES = f"""
    SELECT quote.book_key, coalesce(quote.book_name, quote.book_key), quote.line, quote.price_decimal,
        quote.price_american, quote.book_updated_at, quote.is_bettable, quote.is_sharp
    FROM api.snapshot_quotes AS quote
    WHERE quote.snapshot_id = $1 AND quote.market_key = $2 AND quote.player_id IS NOT DISTINCT FROM $3
        AND quote.outcome = $4 AND ($5 IS NULL OR quote.line = $5)
    ORDER BY {_EASIEST_FIRST.format(quote="quote")}
"""


def snapshot_quotes_for_bet(
    db: duckdb.DuckDBPyConnection,
    snapshot_id: int,
    market_key: str,
    player_id: int | None,
    outcome: str,
    line: float | None = None,
) -> list[BookQuote]:
    """What every book posts for one side in one snapshot, the easiest line first and then the best price.
    With a ``line`` only that one, for an alternate line, which is a market of its own."""
    asked = [snapshot_id, market_key, player_id, outcome, line]
    return [BookQuote(*row) for row in db.execute(_QUOTES, asked).fetchall()]


def bettable_books(db: duckdb.DuckDBPyConnection) -> list[Book]:
    """The books that are collected, those a bet can be made at first."""
    found = db.execute(
        """
        SELECT book_key, name, is_bettable, is_sharp FROM market.books WHERE is_active
        ORDER BY is_bettable DESC, name
        """
    ).fetchall()
    return [Book(*row) for row in found]


_EDGE_STATUSES = """
    SELECT code, label FROM ref.codes WHERE code_type = 'edge_status' ORDER BY sort_order
"""

# The rows swish.backtest.live writes for every live day as one.
_LIVE_TEST = """
    SELECT scores.segment, scores.metric, scores.value, scores.n, scores.ci_low, scores.ci_high, runs.end_date
    FROM output.backtest_runs AS runs
    JOIN output.backtest_scores AS scores USING (backtest_run_id)
    WHERE runs.backtest_run_id = 'live' AND ($1 IS NULL OR runs.end_date >= $1)
        AND scores.segment IN ('rule=flagged|group=props', 'rule=flagged')
"""


def edge_confirmation_progress(db: duckdb.DuckDBPyConnection, live_test_from: date | None) -> LiveTests:
    """How far the live part of the edge confirmation test is, by the last morning's scoring. Nothing where
    no day from ``live_test_from`` on has been scored yet."""
    rows = db.execute(_LIVE_TEST, [live_test_from]).fetchall()

    def of(segment: str) -> LiveTest | None:
        scores = {metric: rest for name, metric, *rest, _ in rows if name == segment}
        if "clv" not in scores:
            return None
        clv, bets, low, high = scores["clv"]
        nothing = (None,)
        return LiveTest(
            bets=int(bets),
            dates=int(scores["clv_dates"][0]),
            clv=clv,
            clv_low=low,
            clv_high=high,
            above_zero=scores.get("clv_above_zero", nothing)[0],
            roi=scores.get("roi", nothing)[0],
            model_edge=scores.get("model_edge", nothing)[0],
        )

    return LiveTests(
        props=of("rule=flagged|group=props"),
        every=of("rule=flagged"),
        through=rows[0][-1] if rows else None,
    )


def edges_page(
    db: duckdb.DuckDBPyConnection,
    day: date,
    run_mode: str,
    statuses: Sequence[str],
    live_test_from: date | None,
) -> EdgesPage:
    """Everything the Edges page reads for a day, in one visit: the bets of some statuses, or every one."""
    return EdgesPage(
        bets=edges_for_day(db, day, run_mode, statuses),
        posted=books_posting(db, day, run_mode, statuses),
        games=games_on(db, day),
        books=bettable_books(db),
        statuses=dict(db.execute(_EDGE_STATUSES).fetchall()),
        test=edge_confirmation_progress(db, live_test_from),
    )


# How the model has done, which the Performance page shows (build step U7).

# The backtest of every live day so far as one.
LIVE = "live"
# The bets the edge confirmation test is of, in output.backtest_scores.
FLAGGED_PROPS = "rule=flagged|group=props"


@dataclass(frozen=True)
class BacktestRecord:
    """A recorded backtest, or every live day so far as one, under the ID ``live``."""

    backtest_run_id: str
    description: str
    start_date: date
    end_date: date
    # development, holdout or live.
    split: str
    level: str
    cutoff_rule: str | None
    hypothesis: str | None
    verdict: str | None
    n_sims: int | None
    # The backtest it was set beside, if any.
    reference_run_id: str | None
    created_at: datetime


@dataclass(frozen=True)
class LiveDay:
    """One live day's flagged props: how many have a close to be set against, their closing line value, and
    the same of every day up to it."""

    day: date
    bets: int
    clv: float
    bets_so_far: int
    clv_so_far: float


@dataclass(frozen=True)
class PerformancePage:
    """Everything the Performance page reads for one backtest."""

    record: BacktestRecord | None
    scores: list[StoredScore]
    # The backtest it was compared with, where that one is recorded too.
    reference: BacktestRecord | None
    reference_scores: list[StoredScore]
    # The live days, whichever backtest is shown.
    days: list[LiveDay]
    test: LiveTests
    # What the overrides of the live days gained, and the flagged bets with and without them.
    override_scores: list[StoredScore]


# The live days' own rows are left out: they are the points of the chart.
_BACKTESTS = f"""
    SELECT backtest_run_id, description, start_date, end_date, split, level, cutoff_rule, hypothesis,
        verdict, n_sims, reference_run_id, created_at
    FROM output.backtest_runs
    WHERE backtest_run_id = '{LIVE}' OR split <> 'live'
    ORDER BY backtest_run_id = '{LIVE}' DESC, created_at DESC, backtest_run_id
"""

_SCORES = """
    SELECT segment, metric, value, n, ci_low, ci_high
    FROM output.backtest_scores
    WHERE backtest_run_id = ?
    ORDER BY segment, metric
"""

# Each live day's row of its flagged props, with the average over every bet up to it.
_LIVE_DAYS = f"""
    SELECT runs.start_date, scores.n, scores.value, CAST(sum(scores.n) OVER so_far AS INTEGER),
        sum(scores.n * scores.value) OVER so_far / sum(scores.n) OVER so_far
    FROM output.backtest_runs AS runs
    JOIN output.backtest_scores AS scores USING (backtest_run_id)
    WHERE runs.split = 'live' AND runs.backtest_run_id <> '{LIVE}' AND scores.metric = 'clv'
        AND scores.segment = '{FLAGGED_PROPS}' AND scores.n > 0
        AND ($1 IS NULL OR runs.start_date >= $1)
    WINDOW so_far AS (ORDER BY runs.start_date ROWS UNBOUNDED PRECEDING)
    ORDER BY runs.start_date
"""


def recorded_backtests(db: duckdb.DuckDBPyConnection) -> list[BacktestRecord]:
    """Every live day as one, where any has been scored, and then each recorded backtest, the newest first."""
    return [BacktestRecord(*row) for row in db.execute(_BACKTESTS).fetchall()]


def backtest_scores(db: duckdb.DuckDBPyConnection, backtest_run_id: str) -> list[StoredScore]:
    """Every score of a backtest."""
    return [StoredScore(*row) for row in db.execute(_SCORES, [backtest_run_id]).fetchall()]


def live_days(db: duckdb.DuckDBPyConnection, live_test_from: date | None) -> list[LiveDay]:
    """The closing line value of each live day's flagged props from ``live_test_from`` on, and of every
    day up to it."""
    return [LiveDay(*row) for row in db.execute(_LIVE_DAYS, [live_test_from]).fetchall()]


def performance_page(
    db: duckdb.DuckDBPyConnection, backtest_run_id: str, live_test_from: date | None
) -> PerformancePage:
    """Everything the Performance page reads for one backtest."""
    known = {one.backtest_run_id: one for one in recorded_backtests(db)}
    record = known.get(backtest_run_id)
    reference = None if record is None else known.get(record.reference_run_id or "")
    return PerformancePage(
        record=record,
        scores=[] if record is None else backtest_scores(db, record.backtest_run_id),
        reference=reference,
        reference_scores=[] if reference is None else backtest_scores(db, reference.backtest_run_id),
        days=live_days(db, live_test_from),
        test=edge_confirmation_progress(db, live_test_from),
        override_scores=override_scores(db),
    )


# Where the projections missed, which the Audit page shows (build step U7).


@dataclass(frozen=True)
class AuditedGame:
    """A finished game beside what the run it is audited on projected. A game with no such run has a
    result alone."""

    game_id: str
    game: str
    away: str
    home: str
    away_score: int
    home_score: int
    run_id: str | None
    cutoff_label: str | None
    # The home team's margin and both teams' points, projected.
    margin: float | None
    total: float | None

    @property
    def result(self) -> str:
        return f"{self.away} {self.away_score}, {self.home} {self.home_score}"

    @property
    def real_margin(self) -> int:
        return self.home_score - self.away_score

    @property
    def real_total(self) -> int:
        return self.home_score + self.away_score


@dataclass(frozen=True)
class FlaggedMiss:
    """A miss the nightly audit flagged, with what a person has said of it and, for a player, the next game
    his team plays."""

    run_id: str
    game_id: str
    game: str
    # The player's ID, or ``game`` for the margin and the total.
    entity_id: str
    player: str | None
    team: str | None
    stat_name: str
    projected: float
    actual: float
    z_score: float
    # structural or shooting.
    kind: str
    is_reviewed: bool
    note: str | None
    next_game_id: str | None
    next_game: str | None

    @property
    def player_id(self) -> int | None:
        return int(self.entity_id) if self.entity_id.isdigit() else None


@dataclass(frozen=True)
class AuditDay:
    """A day's finished games."""

    # The day itself, or the last one before it that has a finished game.
    day: date | None
    games: list[AuditedGame]


_SETTLED_DAY = """
    SELECT max(game_date)
    FROM core.games
    WHERE game_date <= ? AND status = 'final' AND home_score IS NOT NULL AND away_score IS NOT NULL
"""

# Each finished game of a day beside the run swish.backtest.audit takes for it: its pre-tip run, or its
# afternoon run, or its morning run, the newest that passed its checks and had its inputs up to date.
# tests/ui/test_performance_and_audit_queries.py holds the two together.
_AUDITED_GAMES = f"""
    WITH chosen AS (
        SELECT latest.game_id, latest.run_id, latest.cutoff_label
        FROM api.latest_runs AS latest
        JOIN core.games AS game ON game.game_id = latest.game_id
        JOIN output.projection_runs AS runs ON runs.run_id = latest.run_id
        WHERE game.game_date = $1 AND latest.cutoff_label IN (SELECT unnest($2))
            AND coalesce(len(json_keys(runs.stale_inputs)), 0) = 0
        QUALIFY row_number() OVER (
            PARTITION BY latest.game_id
            ORDER BY list_position($2, latest.cutoff_label), latest.cutoff_at DESC, latest.run_id DESC
        ) = 1
    ),
    figures AS (
        SELECT run_id,
            any_value(mean) FILTER (WHERE stat_name = 'margin') AS margin,
            any_value(mean) FILTER (WHERE stat_name = 'total') AS total
        FROM output.projections
        WHERE run_id IN (SELECT run_id FROM chosen) AND entity_type = 'game' AND period = 'full_game'
        GROUP BY run_id
    )
    SELECT game.game_id, {_GAME}, away.abbreviation, home.abbreviation, game.away_score, game.home_score,
        chosen.run_id, chosen.cutoff_label, figures.margin, figures.total
    FROM core.games AS game
    {_TEAMS}
    LEFT JOIN chosen ON chosen.game_id = game.game_id
    LEFT JOIN figures ON figures.run_id = chosen.run_id
    WHERE game.game_date = $1 AND game.status = 'final' AND game.home_score IS NOT NULL
        AND game.away_score IS NOT NULL
    ORDER BY game.tip_at, game.game_id
"""

_FLAGGED_MISSES = f"""
    WITH flags AS (
        SELECT flag.*, TRY_CAST(flag.entity_id AS INTEGER) AS player_id
        FROM output.residual_flags AS flag
        JOIN core.games AS game ON game.game_id = flag.game_id
        WHERE game.game_date = $1
    ),
    -- Each player's team now, which is whose next game an override would be for.
    teams_now AS (
        SELECT player_id, team_id
        FROM ref.rosters
        WHERE known_at <= $2 AND (end_known_at IS NULL OR end_known_at > $2)
            AND player_id IN (SELECT player_id FROM flags)
        QUALIFY row_number() OVER (PARTITION BY player_id ORDER BY known_at DESC, team_id) = 1
    ),
    ahead AS (
        SELECT teams_now.player_id, game.game_id, {_GAME} AS game
        FROM teams_now
        JOIN core.games AS game ON teams_now.team_id IN (game.home_team_id, game.away_team_id)
        {_TEAMS}
        WHERE game.status = 'scheduled' AND game.tip_at > $2
        QUALIFY row_number() OVER (PARTITION BY teams_now.player_id ORDER BY game.tip_at, game.game_id) = 1
    )
    SELECT flags.run_id, flags.game_id, {_GAME}, flags.entity_id, players.full_name, own.abbreviation,
        flags.stat_name, flags.projected, flags.actual, flags.z_score, flags.kind, flags.is_reviewed,
        flags.note, ahead.game_id, ahead.game
    FROM flags
    JOIN core.games AS game ON game.game_id = flags.game_id
    {_TEAMS}
    LEFT JOIN ref.players AS players ON players.player_id = flags.player_id
    LEFT JOIN core.player_games AS box
        ON box.game_id = flags.game_id AND box.player_id = flags.player_id
    LEFT JOIN ref.teams AS own ON own.team_id = box.team_id
    LEFT JOIN ahead ON ahead.player_id = flags.player_id
    ORDER BY abs(flags.z_score) DESC, flags.game_id, flags.entity_id, flags.stat_name
"""


def audited_day(db: duckdb.DuckDBPyConnection, day: date) -> AuditDay:
    """The finished games of a day beside what was projected, or of the last day before it that has any."""
    ((settled,),) = db.execute(_SETTLED_DAY, [day]).fetchall()
    if settled is None:
        return AuditDay(None, [])
    rows = db.execute(_AUDITED_GAMES, [settled, list(reversed(runs.RUNS))]).fetchall()
    return AuditDay(settled, [AuditedGame(*row) for row in rows])


def flagged_misses(db: duckdb.DuckDBPyConnection, day: date, now: datetime) -> list[FlaggedMiss]:
    """The misses flagged in a day's games, the largest first."""
    return [FlaggedMiss(*row) for row in db.execute(_FLAGGED_MISSES, [day, now]).fetchall()]


# The Parlay page (build step U8).


@dataclass(frozen=True)
class ParlayGame:
    """A game of the day and the run its legs are counted on: its newest that passed its checks."""

    game_id: str
    game: str
    home: str
    away: str
    tip_at: datetime | None
    status: str
    # None before there is one.
    run_id: str | None
    run_at: datetime | None
    cutoff_label: str | None
    # The folder of its simulated games, below the data folder. None once they have been dropped.
    sims_path: str | None


class LegKey(NamedTuple):
    """What a leg of a parlay is, whichever run it is counted on."""

    game_id: str
    market_key: str
    player_id: int | None
    # home, away, over, under, yes or no.
    outcome: str
    # From the side of the outcome's team for a spread, and None for a market without one.
    line: float | None


@dataclass(frozen=True)
class ParlaySide:
    """One side of one line of a game's market: what can be a leg, with the run's own chance of it."""

    game_id: str
    home: str
    away: str
    market_key: str
    stat_name: str
    settle_rule: str
    player_id: int | None
    player: str | None
    outcome: str
    line: float | None
    # The run's win and push shares, and the simulated games they are over. None where the pricer stored no
    # such line of the run.
    model_prob: float | None
    push_prob: float | None
    n_games: int | None
    # Whether the market's own line is this one, by the odds the run is read at.
    is_market_line: bool

    @property
    def key(self) -> LegKey:
        return LegKey(self.game_id, self.market_key, self.player_id, self.outcome, self.line)


@dataclass(frozen=True)
class ParlayPage:
    """What the Parlay page shows, in one visit."""

    games: list[ParlayGame]
    # The game that is picked from, and every side its run was priced at. None where no game of the day has a
    # run with its simulated games.
    picked: ParlayGame | None
    sides: list[ParlaySide]
    # The legs chosen, in their order, but for any that is of no game of the day or of no market.
    legs: list[ParlaySide]


_PARLAY_GAMES = f"""
    WITH {_SHOWN_RUNS}
    SELECT game.game_id, {_GAME}, home.abbreviation, away.abbreviation, game.tip_at, game.status,
        shown.run_id, shown.run_at, shown.cutoff_label, shown.sims_path
    FROM core.games AS game
    {_TEAMS}
    LEFT JOIN shown ON shown.game_id = game.game_id
    WHERE game.game_date = $day
    ORDER BY game.tip_at, game.game_id
"""

# The market's own line of each market that has one, from the odds the run is read at. An alternate market
# has a ladder of lines, and none of them is its own.
_MARKET_LINES = """
    market_lines AS (
        SELECT DISTINCT edges.run_id, edges.market_key, edges.player_id, edges.outcome, edges.line
        FROM output.market_edges AS edges
        JOIN priced USING (run_id, market_key, snapshot_id)
        JOIN market.markets AS markets USING (market_key)
        WHERE markets.collect_group <> 'props_alternate'
    )
"""


def _side_of(named: str) -> str:
    """The columns of a ParlaySide, where ``named`` has the market, the player, the side and the line."""
    return f"""
        game.game_id, home.abbreviation, away.abbreviation, {named}.market_key, markets.stat_name,
        markets.settle_rule, {named}.player_id,
        CASE WHEN {named}.player_id IS NOT NULL
            THEN coalesce(players.full_name, 'Player ' || {named}.player_id) END,
        {named}.outcome, {named}.line, stored.model_prob, stored.push_prob, stored.n_games,
        market_lines.run_id IS NOT NULL
    """


# A market's own lines come before its alternate ones, and the players with the most minutes first.
_PRICED_SIDES = f"""
    WITH shown AS (SELECT CAST($run AS VARCHAR) AS run_id),
    {_PRICED.strip()},
    {_MARKET_LINES.strip()}
    SELECT {_side_of("stored")}
    FROM output.market_projections AS stored
    JOIN output.projection_runs AS runs USING (run_id)
    JOIN core.games AS game ON game.game_id = runs.game_id
    {_TEAMS}
    JOIN market.markets AS markets USING (market_key)
    LEFT JOIN ref.players AS players ON players.player_id = stored.player_id
    LEFT JOIN output.projections AS minutes ON minutes.run_id = stored.run_id
        AND minutes.entity_type = 'player' AND minutes.entity_id = CAST(stored.player_id AS VARCHAR)
        AND minutes.stat_name = 'minutes' AND minutes.period = 'full_game'
    LEFT JOIN market_lines ON market_lines.market_key = stored.market_key
        AND market_lines.player_id IS NOT DISTINCT FROM stored.player_id
        AND market_lines.outcome = stored.outcome AND market_lines.line IS NOT DISTINCT FROM stored.line
    WHERE stored.run_id = $run
    ORDER BY stored.player_id IS NOT NULL, minutes.mean DESC NULLS LAST, stored.player_id,
        markets.collect_group DESC, stored.market_key, stored.line,
        CASE WHEN stored.outcome IN ('home', 'over', 'yes') THEN 0 ELSE 1 END
"""

# The legs come as a list for each of their parts. A leg of a market nothing is priced on is left out.
_LEGS = f"""
    WITH {_SHOWN_RUNS},
    legs AS (
        SELECT unnest($games) AS game_id, unnest($markets) AS market_key, unnest($players) AS player_id,
            unnest($outcomes) AS outcome, unnest($lines) AS line, unnest(range(len($games))) AS place
    ),
    {_MARKET_LINES.strip()}
    SELECT {_side_of("legs")}
    FROM legs
    JOIN core.games AS game ON game.game_id = legs.game_id AND game.game_date = $day
    {_TEAMS}
    JOIN market.markets AS markets ON markets.market_key = legs.market_key
        AND markets.collect_group <> 'props_first'
        AND (markets.scope = 'player') = (legs.player_id IS NOT NULL)
    LEFT JOIN ref.players AS players ON players.player_id = legs.player_id
    LEFT JOIN shown ON shown.game_id = legs.game_id
    LEFT JOIN output.market_projections AS stored ON stored.run_id = shown.run_id
        AND stored.market_key = legs.market_key AND stored.outcome = legs.outcome
        AND stored.player_id IS NOT DISTINCT FROM legs.player_id
        AND stored.line IS NOT DISTINCT FROM legs.line
    LEFT JOIN market_lines ON market_lines.run_id = shown.run_id
        AND market_lines.market_key = legs.market_key AND market_lines.outcome = legs.outcome
        AND market_lines.player_id IS NOT DISTINCT FROM legs.player_id
        AND market_lines.line IS NOT DISTINCT FROM legs.line
    ORDER BY legs.place
"""


def parlay_games(db: duckdb.DuckDBPyConnection, day: date) -> list[ParlayGame]:
    """A day's games, the first to tip first, each with the run its legs are counted on."""
    return [ParlayGame(*row) for row in db.execute(_PARLAY_GAMES, {"day": day, "label": None}).fetchall()]


def priced_sides(db: duckdb.DuckDBPyConnection, run_id: str) -> list[ParlaySide]:
    """Every side of every line a run was priced at: the game's first, and then each player's."""
    return [ParlaySide(*row) for row in db.execute(_PRICED_SIDES, {"run": run_id}).fetchall()]


def parlay_legs(db: duckdb.DuckDBPyConnection, day: date, legs: Sequence[LegKey]) -> list[ParlaySide]:
    """The legs chosen, in their order, as each game's run has them. A leg of another day's game or of no
    market there is is left out."""
    if not legs:
        return []
    parts = zip(("games", "markets", "players", "outcomes", "lines"), zip(*legs, strict=True), strict=True)
    asked = {"day": day, "label": None} | {name: list(values) for name, values in parts}
    return [ParlaySide(*row) for row in db.execute(_LEGS, asked).fetchall()]


def parlay_page(
    db: duckdb.DuckDBPyConnection, day: date, now: datetime, game_id: str | None, legs: Sequence[LegKey]
) -> ParlayPage:
    """Everything the Parlay page reads, in one visit: the day's games, what can be picked of one of them and
    the legs chosen. With no game asked for it is the first still to tip that can be picked from, or the
    first."""
    games = parlay_games(db, day)
    held = [game for game in games if game.run_id is not None and game.sims_path is not None]
    asked = [game for game in held if game.game_id == game_id]
    coming = [game for game in held if game.tip_at is None or game.tip_at > now]
    picked = next(iter(asked or coming or held), None)
    sides = [] if picked is None or picked.run_id is None else priced_sides(db, picked.run_id)
    return ParlayPage(games, picked, sides, parlay_legs(db, day, legs))


# The run files, read through a connection to no database (``swish.ui.sim_charts``).

# One player's line in every simulated game he took the floor in.
SIMULATED_LINES = "SELECT * FROM read_parquet(?) WHERE player_id = ? AND seconds > 0 ORDER BY sim"

# Whether each teammate of one player was in uniform in every simulated game, for those who were in some
# share of them between the two given.
SIMULATED_TEAMMATES = """
    SELECT player_id, sim, active, avg(active::INTEGER) OVER (PARTITION BY player_id) AS p_active
    FROM read_parquet($1)
    WHERE player_id <> $2 AND team = (SELECT any_value(team) FROM read_parquet($1) WHERE player_id = $2)
    QUALIFY p_active > $3 AND p_active < $4
    ORDER BY place, sim
"""

# Each player's share of the simulated games on the floor at each half minute of regulation.
SIMULATED_FLOOR = """
    SELECT team, player_id, step, share FROM read_parquet(?) WHERE step < ? ORDER BY team, place, step
"""

# Both teams' points in every simulated game. Team 0 is the home team.
SIMULATED_SCORES = """
    SELECT
        CAST(home.points AS INTEGER) - CAST(away.points AS INTEGER) AS margin,
        CAST(home.points AS INTEGER) + CAST(away.points AS INTEGER) AS total
    FROM read_parquet($1) AS home
    JOIN read_parquet($1) AS away ON away.sim = home.sim AND away.team = 1
    WHERE home.team = 0
    ORDER BY home.sim
"""
