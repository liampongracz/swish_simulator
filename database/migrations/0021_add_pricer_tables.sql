-- The pricer's tables: the market's view of each snapshot, the fitted-model register, the projection
-- runs and what the pricer makes of them, and the views the backtest and the UI read. The design is
-- in the Pricer tab and the Database schema tab. What was chosen is in
-- docs/decisions/2026-12-16-the-pricer.md.
--
-- Four of these tables have a key with a part that can be empty: a game market has no player and a
-- moneyline has no line. DuckDB refuses an empty part in a primary key and lets duplicates through a
-- plain unique rule, so each gets a unique index that counts empty as a value.

-- One row per snapshot, market, player and outcome, and per line for an alternate market: the
-- market's view once the vig is removed, computed by the pricer from market.odds alone. It can be
-- rebuilt with the rest of the market schema, by `swish pricer consensus`.
CREATE TABLE market.consensus (
    snapshot_id BIGINT NOT NULL,
    market_key VARCHAR NOT NULL,
    player_id INTEGER,
    outcome VARCHAR NOT NULL,
    line DOUBLE,
    market_prob DOUBLE NOT NULL,
    market_prob_power DOUBLE,
    n_books INTEGER NOT NULL,
    avg_vig DOUBLE,
    is_thin BOOLEAN NOT NULL,
    is_one_sided BOOLEAN NOT NULL,
    code_commit VARCHAR
);
CREATE UNIQUE INDEX consensus_key ON market.consensus (
    snapshot_id, market_key, coalesce(player_id, -1), outcome, coalesce(line, 'NaN'::DOUBLE)
);

-- One row per fitted model, and per version of the pricer's settings.
CREATE TABLE model.model_versions (
    model_version_id VARCHAR PRIMARY KEY,
    component VARCHAR NOT NULL,
    feature_set_id VARCHAR,
    train_start DATE,
    train_end DATE,
    code_commit VARCHAR,
    params_path VARCHAR,
    metrics JSON,
    status VARCHAR NOT NULL,
    fitted_at TIMESTAMPTZ NOT NULL
);

-- One row per simulation run, written from the run's record by whoever keeps the run.
CREATE TABLE output.projection_runs (
    run_id VARCHAR PRIMARY KEY,
    game_id VARCHAR NOT NULL,
    run_type VARCHAR NOT NULL,
    cutoff_at TIMESTAMPTZ NOT NULL,
    run_at TIMESTAMPTZ NOT NULL,
    feature_set_id VARCHAR NOT NULL,
    model_versions JSON,
    override_ids BIGINT[],
    n_sims INTEGER NOT NULL,
    seed BIGINT NOT NULL,
    sims_path VARCHAR,
    backtest_run_id VARCHAR,
    stage VARCHAR NOT NULL,
    base_run_id VARCHAR,
    context_hash VARCHAR NOT NULL,
    code_commit VARCHAR,
    runtime_seconds DOUBLE NOT NULL,
    checks_passed BOOLEAN NOT NULL,
    checks JSON,
    cutoff_label VARCHAR,
    request_id BIGINT,
    stale_inputs JSON
);

-- One row per run, entity, statistic and period: the simulated values summarized.
CREATE TABLE output.projections (
    run_id VARCHAR NOT NULL,
    entity_type VARCHAR NOT NULL,
    entity_id VARCHAR NOT NULL,
    stat_name VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    mean DOUBLE NOT NULL,
    sd DOUBLE,
    p10 DOUBLE,
    p25 DOUBLE,
    p50 DOUBLE,
    p75 DOUBLE,
    p90 DOUBLE,
    p_plays DOUBLE,
    is_bimodal BOOLEAN NOT NULL,
    PRIMARY KEY (run_id, entity_type, entity_id, stat_name, period)
);

-- One row per run and priced line: the model's shares alone, which don't change when the odds do.
CREATE TABLE output.market_projections (
    run_id VARCHAR NOT NULL,
    market_key VARCHAR NOT NULL,
    player_id INTEGER,
    outcome VARCHAR NOT NULL,
    line DOUBLE,
    model_prob DOUBLE NOT NULL,
    push_prob DOUBLE NOT NULL,
    fair_price_american INTEGER,
    n_games INTEGER NOT NULL
);
CREATE UNIQUE INDEX market_projections_key ON output.market_projections (
    run_id, market_key, coalesce(player_id, -1), outcome, coalesce(line, 'NaN'::DOUBLE)
);

-- One row per run, snapshot, market, player and outcome, and per line for an alternate market: the
-- model beside the market, and the best price on offer.
CREATE TABLE output.market_edges (
    run_id VARCHAR NOT NULL,
    snapshot_id BIGINT NOT NULL,
    market_key VARCHAR NOT NULL,
    player_id INTEGER,
    outcome VARCHAR NOT NULL,
    line DOUBLE,
    model_prob DOUBLE NOT NULL,
    market_prob DOUBLE NOT NULL,
    edge DOUBLE NOT NULL,
    blend_prob DOUBLE,
    best_book_key VARCHAR,
    best_line DOUBLE,
    best_price_decimal DOUBLE,
    best_model_prob DOUBLE,
    prob_se DOUBLE,
    ev DOUBLE,
    is_off_market BOOLEAN NOT NULL,
    status VARCHAR NOT NULL,
    priced_at TIMESTAMPTZ NOT NULL,
    code_commit VARCHAR
);
CREATE UNIQUE INDEX market_edges_key ON output.market_edges (
    run_id, snapshot_id, market_key, coalesce(player_id, -1), outcome, coalesce(line, 'NaN'::DOUBLE)
);

-- The closing prices: every price of each game's closing snapshots, game lines and props, with the
-- late mark. The pricer, the backtest and the UI read it. Nothing on the model's side may.
CREATE VIEW api.closing_lines AS
SELECT
    snapshots.game_id,
    snapshots.snapshot_id,
    snapshots.market_set,
    snapshots.snapshot_at,
    snapshots.slot_at,
    snapshots.starts_at,
    snapshots.is_late_close,
    odds.book_key,
    odds.market_key,
    odds.player_id,
    odds.player_name,
    odds.outcome,
    odds.line,
    odds.price_decimal,
    odds.price_american,
    odds.book_updated_at
FROM market.odds_snapshots AS snapshots
JOIN market.odds AS odds ON odds.snapshot_id = snapshots.snapshot_id
WHERE snapshots.snapshot_label = 'closing';

-- For each game, its newest live run that passed its checks, and its newest morning, afternoon and
-- pre-tip runs.
CREATE VIEW api.latest_runs AS
WITH ranked AS (
    SELECT
        runs.*,
        row_number() OVER (PARTITION BY runs.game_id ORDER BY runs.run_at DESC, runs.run_id DESC) AS newest,
        row_number() OVER (
            PARTITION BY runs.game_id, runs.cutoff_label ORDER BY runs.run_at DESC, runs.run_id DESC
        ) AS newest_of_label
    FROM output.projection_runs AS runs
    WHERE runs.run_type = 'live' AND runs.checks_passed
)
SELECT
    game_id,
    run_id,
    cutoff_label,
    cutoff_at,
    run_at,
    stage,
    newest = 1 AS is_newest
FROM ranked
WHERE newest = 1 OR (cutoff_label IS NOT NULL AND newest_of_label = 1);

-- The edges of each upcoming game's newest live run, priced against the newest snapshot of each
-- market set it has been priced against.
CREATE VIEW api.latest_edges AS
WITH newest_runs AS (
    SELECT latest.game_id, latest.run_id
    FROM api.latest_runs AS latest
    JOIN core.games AS games ON games.game_id = latest.game_id
    WHERE latest.is_newest AND games.status = 'scheduled'
),
priced AS (
    SELECT DISTINCT edges.run_id, edges.snapshot_id, snapshots.market_set, snapshots.snapshot_at
    FROM output.market_edges AS edges
    JOIN newest_runs USING (run_id)
    JOIN market.odds_snapshots AS snapshots ON snapshots.snapshot_id = edges.snapshot_id
),
newest_snapshots AS (
    SELECT run_id, snapshot_id
    FROM priced
    QUALIFY snapshot_at = max(snapshot_at) OVER (PARTITION BY run_id, market_set)
)
SELECT newest_runs.game_id, edges.*
FROM output.market_edges AS edges
JOIN newest_snapshots USING (run_id, snapshot_id)
JOIN newest_runs USING (run_id);
