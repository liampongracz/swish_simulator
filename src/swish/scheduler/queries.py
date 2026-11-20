"""Every SQL statement the scheduler runs. The tables themselves are in database/migrations."""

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
