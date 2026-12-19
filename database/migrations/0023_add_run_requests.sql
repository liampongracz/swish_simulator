-- The run queue: every projection run starts as a row here. The design is in the Scheduler tab, under
-- "When projections are run", and the columns are the Database schema tab's. What was chosen is in
-- docs/decisions/2026-12-19-the-run-queue.md.

-- One row per request to run a game at a cutoff. The react lane adds the three scored requests of
-- each game and a news request when something the game depends on changes, and the UI will add its
-- own. The run lane takes them in order: what-if runs, then the scored runs, then news runs by the
-- earliest tip. A game has at most one news request waiting: a newer one replaces it. A row is
-- never deleted, so the queue is also the record of what was asked for and what became of it.
CREATE TABLE ops.run_requests (
    request_id BIGINT PRIMARY KEY,
    game_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    reason VARCHAR,
    cutoff_at TIMESTAMPTZ NOT NULL,
    due_at TIMESTAMPTZ NOT NULL,
    requested_at TIMESTAMPTZ NOT NULL,
    requested_by VARCHAR NOT NULL,
    override_ids BIGINT[],
    base_run_id VARCHAR,
    status VARCHAR NOT NULL,
    run_id VARCHAR,
    finished_at TIMESTAMPTZ,
    message VARCHAR
);
