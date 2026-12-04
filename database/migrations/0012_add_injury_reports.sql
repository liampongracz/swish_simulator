-- The table the injury report parser fills, and the keywords that sort a printed reason into a
-- category.

-- One row per player per published report, and one per team that hadn't filed when it came out.
CREATE TABLE pregame.injury_reports (
    report_at TIMESTAMPTZ NOT NULL,
    game_id VARCHAR NOT NULL,
    team_id INTEGER NOT NULL,
    player_id INTEGER,
    player_name_raw VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    reason VARCHAR,
    reason_category VARCHAR,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (report_at, game_id, team_id, player_name_raw)
);

-- A reason that holds a keyword gets that keyword's category. The lowest sort_order that matches wins.
CREATE TABLE ref.reason_keywords (
    keyword VARCHAR PRIMARY KEY,
    reason_category VARCHAR NOT NULL,
    sort_order INTEGER NOT NULL
);
