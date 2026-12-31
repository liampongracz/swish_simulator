"""Every SQL statement the scheduler runs. The tables themselves are in database/migrations."""

from swish.db.run_queue import REQUEST_COLUMNS

_UPSERT_JOB_RUNS = """
    INSERT INTO ops.job_runs (
        run_id, job_name, lane, target, due_at, attempt, trigger, started_at, finished_at, status,
        rows_written, message, code_commit, log_path
    )
    VALUES {rows}
    ON CONFLICT (run_id) DO UPDATE SET
        finished_at = EXCLUDED.finished_at,
        status = EXCLUDED.status,
        rows_written = EXCLUDED.rows_written,
        message = EXCLUDED.message
"""
_ONE_JOB_RUN = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def upsert_job_runs(rows: int) -> str:
    """One statement that adds ``rows`` runs to the run log, with the columns in the order
    ``job_runs.row_of`` gives them. A run that is already there has its end brought up to date.
    """
    return _UPSERT_JOB_RUNS.format(rows=", ".join([_ONE_JOB_RUN] * rows))


# The whole run log, for comparing a rebuilt one with the one before it.
JOB_RUNS = """
    SELECT run_id, job_name, lane, target, due_at, attempt, trigger, started_at, finished_at, status,
           rows_written, message, code_commit, log_path
    FROM ops.job_runs
    ORDER BY run_id
"""


_UPSERT_ALERTS = """
    INSERT INTO ops.alerts (
        alert_id, alert_key, level, job_name, target, message, opened_at, last_seen_at, closed_at,
        sent_at, send_count
    )
    VALUES {rows}
    ON CONFLICT (alert_id) DO UPDATE SET
        level = EXCLUDED.level,
        job_name = EXCLUDED.job_name,
        target = EXCLUDED.target,
        message = EXCLUDED.message,
        last_seen_at = EXCLUDED.last_seen_at,
        closed_at = EXCLUDED.closed_at,
        sent_at = EXCLUDED.sent_at,
        send_count = EXCLUDED.send_count
"""
_ONE_ALERT = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def upsert_alerts(rows: int) -> str:
    """One statement that adds ``rows`` alerts, with the columns in the order ``alerts.row_of`` gives
    them. An alert that is already there is brought up to date.
    """
    return _UPSERT_ALERTS.format(rows=", ".join([_ONE_ALERT] * rows))


ALERTS = """
    SELECT alert_id, alert_key, level, job_name, target, message, opened_at, last_seen_at, closed_at,
           sent_at, send_count
    FROM ops.alerts
    ORDER BY alert_id
"""

_UPSERT_HEALTH_CHECKS = """
    INSERT INTO ops.health_checks (check_date, item, status, value, message, computed_at)
    VALUES {rows}
    ON CONFLICT (check_date, item) DO UPDATE SET
        status = EXCLUDED.status,
        value = EXCLUDED.value,
        message = EXCLUDED.message,
        computed_at = EXCLUDED.computed_at
"""
_ONE_HEALTH_CHECK = "(?, ?, ?, ?, ?, ?)"


def upsert_health_checks(rows: int) -> str:
    """One statement that writes ``rows`` items of a day's health summary, in the order
    ``health.row_of`` gives them. Writing a day again replaces it.
    """
    return _UPSERT_HEALTH_CHECKS.format(rows=", ".join([_ONE_HEALTH_CHECK] * rows))


HEALTH_CHECKS = """
    SELECT check_date, item, status, value, message, computed_at
    FROM ops.health_checks
    ORDER BY check_date, item
"""

# The run queue.

_REQUESTS = f"SELECT {', '.join(f'requests.{name}' for name in REQUEST_COLUMNS)}"

REQUEST = f"{_REQUESTS} FROM ops.run_requests AS requests WHERE requests.request_id = ?"

# A game's request of one scored kind whose cutoff is on one Eastern day, given as that day's start
# and end. A game is run once at each of the day's three cutoffs, however often it is looked at.
SCORED_REQUEST = """
    SELECT request_id
    FROM ops.run_requests
    WHERE game_id = ? AND kind = ? AND status <> 'replaced' AND cutoff_at >= ? AND cutoff_at < ?
    LIMIT 1
"""

# A scored run takes the place of the news request waiting for its game (as a newer news request
# does, in swish.db.run_queue): only of news it will read, asked for at or before its cutoff. News that
# came after the cutoff still needs a run of its own.
REPLACE_NEWS_BEFORE = """
    UPDATE ops.run_requests
    SET status = 'replaced', finished_at = ?, message = ?
    WHERE game_id = ? AND kind = 'news' AND status = 'waiting' AND requested_at <= ?
"""

# The request the run lane takes next: a what-if run first, since someone is waiting for it, then
# the scored runs by when each should start, then the news runs with the earliest tip first. Given as
# well are the games to leave waiting, and the moment a news run's game must tip before, or none.
NEXT_REQUEST = f"""
    {_REQUESTS}
    FROM ops.run_requests AS requests
    LEFT JOIN core.games AS games ON games.game_id = requests.game_id
    WHERE requests.status = 'waiting' AND requests.due_at <= ?
      AND (requests.kind = 'what_if' OR NOT list_contains(?::VARCHAR[], requests.game_id))
      AND (requests.kind <> 'news' OR coalesce(games.tip_at < ?::TIMESTAMPTZ, true))
    ORDER BY
        CASE requests.kind WHEN 'what_if' THEN 0 WHEN 'news' THEN 2 ELSE 1 END,
        CASE WHEN requests.kind = 'news' THEN games.tip_at ELSE requests.due_at END NULLS LAST,
        requests.request_id
    LIMIT 1
"""

TAKE_REQUEST = "UPDATE ops.run_requests SET status = 'running', cutoff_at = ? WHERE request_id = ?"

# The run a request has so far: a what-if run's first look while the rest of its games are played, or a
# scored run whose shadow run is still to be made.
NOTE_RUN = "UPDATE ops.run_requests SET run_id = ? WHERE request_id = ?"

FINISH_REQUEST = """
    UPDATE ops.run_requests
    SET status = ?, finished_at = ?, run_id = coalesce(?, run_id), message = ?
    WHERE request_id = ?
"""

# The scored requests still waiting whose cutoff is before a moment, each with whether its game
# can still be run: it is on the schedule and tips after another moment.
LATE_SCORED = f"""
    {_REQUESTS},
        coalesce(games.status = 'scheduled' AND (games.tip_at IS NULL OR games.tip_at > ?), false)
    FROM ops.run_requests AS requests
    LEFT JOIN core.games AS games ON games.game_id = requests.game_id
    WHERE requests.status = 'waiting' AND requests.kind IN ('morning', 'afternoon', 'pre_tip')
      AND requests.cutoff_at < ?
    ORDER BY requests.request_id
"""

# The requests still waiting for a game that has tipped, or that the schedule no longer has as to be
# played: postponed, under way or over.
WAITING_FOR_NO_GAME = f"""
    {_REQUESTS}, games.status
    FROM ops.run_requests AS requests
    JOIN core.games AS games ON games.game_id = requests.game_id
    WHERE requests.status = 'waiting' AND (games.status <> 'scheduled' OR games.tip_at <= ?)
    ORDER BY requests.request_id
"""

WAITING_OF_GAME = f"""
    {_REQUESTS}
    FROM ops.run_requests AS requests
    WHERE requests.status = 'waiting' AND requests.game_id = ?
    ORDER BY requests.request_id
"""

WAITING_AT_CUTOFF = f"""
    {_REQUESTS}
    FROM ops.run_requests AS requests
    WHERE requests.status = 'waiting' AND requests.kind IN ('morning', 'afternoon', 'pre_tip')
      AND requests.cutoff_at = ? AND requests.request_id <> ?
    ORDER BY requests.due_at, requests.request_id
"""

RUNNING_REQUESTS = f"""
    {_REQUESTS}
    FROM ops.run_requests AS requests
    WHERE requests.status = 'running'
    ORDER BY requests.request_id
"""

# The live run a request made, if it was made and priced, and whether its shadow run is still owed: it had
# an override in it, and no run without them stands beside it.
RUN_MADE = """
    SELECT
        made.run_id,
        len(coalesce(made.override_ids, [])) > 0 AND NOT EXISTS (
            SELECT 1
            FROM output.projection_runs AS shadow
            WHERE shadow.run_type = 'shadow' AND shadow.checks_passed AND shadow.base_run_id = made.run_id
        )
    FROM output.projection_runs AS made
    WHERE made.request_id = ? AND made.run_type = 'live' AND made.checks_passed
    ORDER BY made.run_at DESC, made.run_id DESC
    LIMIT 1
"""

RETURN_REQUEST = "UPDATE ops.run_requests SET status = 'waiting', message = ? WHERE request_id = ?"

# What the queue's file holds: the requests that wait or run, the count of each status among those
# made since a moment, and those missed or failed since another.
OPEN_REQUESTS = f"""
    {_REQUESTS}
    FROM ops.run_requests AS requests
    WHERE requests.status IN ('waiting', 'running')
    ORDER BY requests.due_at, requests.request_id
"""

REQUEST_COUNTS = """
    SELECT status, count(*) FROM ops.run_requests WHERE requested_at >= ? GROUP BY status ORDER BY status
"""

REQUESTS_GONE_WRONG = f"""
    {_REQUESTS}
    FROM ops.run_requests AS requests
    WHERE requests.status IN ('missed', 'failed') AND requests.finished_at >= ?
    ORDER BY requests.request_id
"""

# What request_runs looks at each minute.

# The games still to be played that tip after one moment and at or before another.
GAMES_IN_VIEW = """
    SELECT game_id, game_date, tip_at
    FROM core.games
    WHERE status = 'scheduled' AND tip_at > ? AND tip_at <= ?
    ORDER BY tip_at, game_id
"""

# A game's request of each scored kind with a cutoff since a moment, whatever became of it.
SCORED_REQUESTS_SINCE = """
    SELECT game_id, kind, cutoff_at
    FROM ops.run_requests
    WHERE kind IN ('morning', 'afternoon', 'pre_tip') AND status <> 'replaced' AND cutoff_at >= ?
"""

# How many of the files at these paths the parsers have read, or tried to. One that was read and waits
# for the schedule is still pending, and its other games' rows are in the tables.
FILES_READ = """
    SELECT count(*)
    FROM ops.source_files
    WHERE path IN (SELECT unnest(?)) AND (parse_status <> 'pending' OR parsed_at IS NOT NULL)
"""

# What the newest injury report says of each game: each player listed and his status. A report covers
# whole days, so the newest one is the newest of any game on the same day. Where that one doesn't list the
# game at all, its last listed player has been cleared, and the older listings no longer hold.
INJURY_LISTINGS = """
    SELECT report.game_id, report.team_id, report.player_name_raw, report.status, report.reason_category
    FROM pregame.injury_reports AS report
    JOIN (
        SELECT target.game_id, max(reports.report_at) AS report_at
        FROM core.games AS target
        JOIN core.games AS same_day ON same_day.game_date = target.game_date
        JOIN pregame.injury_reports AS reports ON reports.game_id = same_day.game_id
        WHERE target.game_id IN (SELECT unnest(?))
        GROUP BY target.game_id
    ) AS newest ON newest.game_id = report.game_id AND newest.report_at = report.report_at
    ORDER BY report.game_id, report.team_id, report.player_name_raw
"""

# The newest posted version of each team's lineup for each game.
POSTED_LINEUPS = """
    SELECT lineup.game_id, lineup.team_id, lineup.player_id, lineup.lineup_type, lineup.is_starter,
        lineup.is_active
    FROM pregame.lineups AS lineup
    JOIN (
        SELECT game_id, team_id, max(known_at) AS known_at
        FROM pregame.lineups
        WHERE game_id IN (SELECT unnest(?)) AND NOT is_backfill AND lineup_type <> 'actual'
        GROUP BY game_id, team_id
    ) AS newest
      ON newest.game_id = lineup.game_id AND newest.team_id = lineup.team_id
     AND newest.known_at = lineup.known_at
    WHERE NOT lineup.is_backfill AND lineup.lineup_type <> 'actual'
    ORDER BY lineup.game_id, lineup.team_id, lineup.lineup_type, lineup.player_id
"""

# The newest posted version of each game's referees.
POSTED_REFEREES = """
    SELECT referee.game_id, referee.official_name_raw, referee.role
    FROM pregame.referee_assignments AS referee
    JOIN (
        SELECT game_id, max(known_at) AS known_at
        FROM pregame.referee_assignments
        WHERE game_id IN (SELECT unnest(?)) AND NOT is_backfill
        GROUP BY game_id
    ) AS newest ON newest.game_id = referee.game_id AND newest.known_at = referee.known_at
    WHERE NOT referee.is_backfill
    ORDER BY referee.game_id, referee.official_name_raw
"""

# The fitted models in use. The pricer's settings are left out: a new version of them prices the
# stored runs again, and no game is simulated for it.
ACTIVE_MODELS = """
    SELECT component, model_version_id
    FROM model.model_versions
    WHERE status = 'active' AND component <> 'pricer'
    ORDER BY component, model_version_id
"""

# The games among these that a run was started for between two moments.
GAMES_RUN_BETWEEN = """
    SELECT DISTINCT game_id
    FROM ops.run_requests
    WHERE game_id IN (SELECT unnest(?)) AND status IN ('running', 'done')
      AND requested_at >= ? AND requested_at < ?
"""

# The games among these that have been run at all: a run of them is done or under way.
GAMES_RUN = """
    SELECT DISTINCT game_id
    FROM ops.run_requests
    WHERE game_id IN (SELECT unnest(?)) AND status IN ('running', 'done')
"""

# What a projection run reads beside its game's features.

# The game a request is for, as the schedule has it now.
GAME_OF_REQUEST = "SELECT season, season_type, status, tip_at FROM core.games WHERE game_id = ?"

# The newest live run of a game that passed its checks.
NEWEST_RUN_OF_GAME = "SELECT run_id FROM api.latest_runs WHERE is_newest AND game_id = ?"

# The Monday refit's register.

ACTIVE_MODEL = """
    SELECT model_version_id
    FROM model.model_versions
    WHERE component = ? AND status = 'active'
    ORDER BY fitted_at DESC, model_version_id DESC
    LIMIT 1
"""

RETIRE_MODELS = """
    UPDATE model.model_versions
    SET status = 'retired'
    WHERE component = ? AND status = 'active' AND model_version_id <> ?
"""

DELETE_MODEL = "DELETE FROM model.model_versions WHERE model_version_id = ?"

INSERT_MODEL = """
    INSERT INTO model.model_versions (
        model_version_id, component, feature_set_id, train_start, train_end, code_commit, params_path,
        metrics, status, fitted_at
    ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, 'active', ?)
"""

# The next game still to be played that tips after a moment.
NEXT_GAME = """
    SELECT game_id, season, season_type
    FROM core.games
    WHERE status = 'scheduled' AND tip_at > ?
    ORDER BY tip_at, game_id
    LIMIT 1
"""

# What the weekly tidy step reads and deletes.

GAMES_TO_PLAY = "SELECT game_id FROM core.games WHERE status = 'scheduled' AND (tip_at IS NULL OR tip_at > ?)"

# The live runs that can be a game's projection: priced, and past every check.
LIVE_RUNS_THAT_PASSED = "SELECT run_id FROM output.projection_runs WHERE run_type = 'live' AND checks_passed"

FORGET_RUN_FOLDERS = "UPDATE output.projection_runs SET sims_path = NULL WHERE run_id IN (SELECT unnest(?))"

COUNT_OLD_DRAFTS = "SELECT count(*) FROM model.overrides WHERE is_draft AND entered_at < ?"

DELETE_OLD_DRAFTS = "DELETE FROM model.overrides WHERE is_draft AND entered_at < ?"

# What the health summary says of a day's runs: the requests with a cutoff in the day, counted by
# whether they are scored and how they ended, each count with the longest time one of its runs
# started after it was due.
REQUESTS_OF_DAY = """
    SELECT
        CASE
            WHEN requests.kind IN ('morning', 'afternoon', 'pre_tip') THEN 'scored'
            WHEN requests.kind = 'what_if' THEN 'what_if'
            ELSE 'news'
        END AS family,
        requests.status,
        count(*),
        max(epoch(runs.run_at) - epoch(requests.due_at))
    FROM ops.run_requests AS requests
    LEFT JOIN output.projection_runs AS runs ON runs.run_id = requests.run_id
    WHERE requests.cutoff_at >= ? AND requests.cutoff_at < ?
    GROUP BY ALL
    ORDER BY ALL
"""
