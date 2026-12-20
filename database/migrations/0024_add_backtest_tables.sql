-- The record of every backtest and its scores, and the nightly audit's flagged misses. The design is
-- in the Backtest and scoring tab, under "What gets recorded" and "Live tracking", and the columns
-- are the Database schema tab's. What was chosen is in
-- docs/decisions/2026-12-20-closing-line-value.md.

-- One row per backtest: what was tested, on which games and how. A morning's scoring of the live
-- runs of one day is a row too, with the split 'live', and so is the running score of every live
-- day so far, under the ID 'live'.
CREATE TABLE output.backtest_runs (
    backtest_run_id VARCHAR PRIMARY KEY,
    description VARCHAR NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    cutoff_rule VARCHAR,
    layers JSON,
    hypothesis VARCHAR,
    level VARCHAR NOT NULL,
    split VARCHAR NOT NULL,
    roster_mode VARCHAR NOT NULL,
    feature_set_id VARCHAR,
    n_sims INTEGER,
    reference_run_id VARCHAR,
    scores_path VARCHAR,
    verdict VARCHAR,
    code_commit VARCHAR,
    created_at TIMESTAMPTZ NOT NULL
);

-- One row per backtest, segment and metric, so a new metric adds rows.
CREATE TABLE output.backtest_scores (
    backtest_run_id VARCHAR NOT NULL,
    segment VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    value DOUBLE NOT NULL,
    n INTEGER NOT NULL,
    ci_low DOUBLE,
    ci_high DOUBLE,
    PRIMARY KEY (backtest_run_id, segment, metric)
);

-- One row per miss the nightly audit flags. Nothing writes it yet: the audit comes with the
-- Performance and Audit pages.
CREATE TABLE output.residual_flags (
    run_id VARCHAR NOT NULL,
    game_id VARCHAR NOT NULL,
    entity_id VARCHAR NOT NULL,
    stat_name VARCHAR NOT NULL,
    projected DOUBLE NOT NULL,
    actual DOUBLE NOT NULL,
    z_score DOUBLE,
    kind VARCHAR NOT NULL,
    is_reviewed BOOLEAN NOT NULL DEFAULT false,
    note VARCHAR,
    PRIMARY KEY (run_id, entity_id, stat_name)
);
