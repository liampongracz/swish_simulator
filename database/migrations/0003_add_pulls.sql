-- The pull log: one row for each planned pull.
-- It is loaded from the collectors' plan files and their records of each try, so it can be rebuilt.

CREATE TABLE ops.pulls (
    pull_id BIGINT PRIMARY KEY,
    source VARCHAR NOT NULL,
    endpoint VARCHAR NOT NULL,
    params JSON,
    game_id VARCHAR,
    slot_at TIMESTAMPTZ,
    reason VARCHAR NOT NULL,
    due_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ,
    status VARCHAR NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error VARCHAR,
    finished_at TIMESTAMPTZ,
    credits_used INTEGER
);
