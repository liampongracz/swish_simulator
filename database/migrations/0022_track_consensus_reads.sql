-- What the review of the pricer asked of its tables. What was chosen is in
-- docs/decisions/2026-12-16-the-pricer.md.

-- One row per odds snapshot the pricer has read into market.consensus, with how many rows it gave. A
-- snapshot of markets the pricer doesn't price, such as first baskets, or whose every price was
-- dropped, gives none, and is read once all the same: the minute's job looks here, not at
-- market.consensus, for what it hasn't read.
CREATE TABLE market.consensus_reads (
    snapshot_id BIGINT PRIMARY KEY,
    consensus_rows INTEGER NOT NULL,
    read_at TIMESTAMPTZ NOT NULL,
    code_commit VARCHAR
);

INSERT INTO market.consensus_reads
SELECT snapshot_id, count(*), current_timestamp, any_value(code_commit)
FROM market.consensus
GROUP BY snapshot_id;

-- The edges of each upcoming game's newest live run, priced against the newest snapshot of each
-- market it has been priced against. By market and not by market set, so the props of one pull
-- made in several calls are each shown from their own newest call.
CREATE OR REPLACE VIEW api.latest_edges AS
WITH newest_runs AS (
    SELECT latest.game_id, latest.run_id
    FROM api.latest_runs AS latest
    JOIN core.games AS games ON games.game_id = latest.game_id
    WHERE latest.is_newest AND games.status = 'scheduled'
),
priced AS (
    SELECT DISTINCT edges.run_id, edges.snapshot_id, edges.market_key, snapshots.snapshot_at
    FROM output.market_edges AS edges
    JOIN newest_runs USING (run_id)
    JOIN market.odds_snapshots AS snapshots ON snapshots.snapshot_id = edges.snapshot_id
),
newest_snapshots AS (
    SELECT run_id, snapshot_id, market_key
    FROM priced
    QUALIFY row_number() OVER (
        PARTITION BY run_id, market_key ORDER BY snapshot_at DESC, snapshot_id DESC
    ) = 1
)
SELECT newest_runs.game_id, edges.*
FROM output.market_edges AS edges
JOIN newest_snapshots USING (run_id, snapshot_id, market_key)
JOIN newest_runs USING (run_id);
