-- The run log: one row for each run of a scheduled job or chain step.
-- It is loaded from the files the lanes write under state/job_runs, so it can be rebuilt.

CREATE TABLE ops.job_runs (
    run_id BIGINT PRIMARY KEY,
    job_name VARCHAR NOT NULL,
    lane VARCHAR NOT NULL,
    target VARCHAR,
    due_at TIMESTAMPTZ,
    attempt INTEGER NOT NULL DEFAULT 1,
    trigger VARCHAR NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    status VARCHAR NOT NULL DEFAULT 'running',
    rows_written INTEGER,
    message VARCHAR,
    code_commit VARCHAR,
    log_path VARCHAR
);
