-- The archive manifest: one row for each file in the raw archive.
-- It is loaded from the companion files, which also hold each file's ID, so it can be rebuilt.

CREATE TABLE ops.source_files (
    file_id BIGINT PRIMARY KEY,
    source VARCHAR NOT NULL,
    endpoint VARCHAR NOT NULL,
    params JSON,
    game_id VARCHAR,
    game_date DATE,
    fetched_at TIMESTAMPTZ NOT NULL,
    path VARCHAR NOT NULL UNIQUE,
    http_status INTEGER,
    content_hash VARCHAR NOT NULL,
    parse_status VARCHAR NOT NULL DEFAULT 'pending',
    parse_error VARCHAR,
    pull_id BIGINT,
    is_backfill BOOLEAN NOT NULL DEFAULT false
);
