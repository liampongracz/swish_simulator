-- The table the referee parser fills.

-- One row per official per game per version of the referee assignments page, and one per official
-- for each game no saved page lists, copied from the game's box score.
CREATE TABLE pregame.referee_assignments (
    game_id VARCHAR NOT NULL,
    official_id INTEGER,
    official_name_raw VARCHAR NOT NULL,
    jersey_num INTEGER,
    role VARCHAR,
    known_at TIMESTAMPTZ NOT NULL,
    is_backfill BOOLEAN NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, official_name_raw, known_at)
);
