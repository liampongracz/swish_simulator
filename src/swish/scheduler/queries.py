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
