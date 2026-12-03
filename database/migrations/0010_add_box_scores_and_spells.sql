-- The tables the box score and rotation parsers fill, the officials they name, and the log of every
-- attempt to load a game.

-- What the box score says of the game itself. The schedule parser never writes these.
ALTER TABLE core.games ADD COLUMN attendance INTEGER;
ALTER TABLE core.games ADD COLUMN duration_minutes INTEGER;

-- The team's line beyond the counts its players add up to.
ALTER TABLE core.team_games ADD COLUMN team_rebounds INTEGER;
ALTER TABLE core.team_games ADD COLUMN team_turnovers INTEGER;
ALTER TABLE core.team_games ADD COLUMN period_points INTEGER[];

CREATE TABLE core.player_games (
    game_id VARCHAR NOT NULL,
    player_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    is_starter BOOLEAN NOT NULL,
    status VARCHAR NOT NULL,
    status_reason VARCHAR,
    seconds INTEGER,
    points INTEGER,
    fgm INTEGER,
    fga INTEGER,
    fg3m INTEGER,
    fg3a INTEGER,
    ftm INTEGER,
    fta INTEGER,
    oreb INTEGER,
    dreb INTEGER,
    ast INTEGER,
    stl INTEGER,
    blk INTEGER,
    tov INTEGER,
    pf INTEGER,
    plus_minus INTEGER,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, player_id)
);

CREATE TABLE core.player_game_stats (
    game_id VARCHAR NOT NULL,
    player_id INTEGER NOT NULL,
    stat_group VARCHAR NOT NULL,
    stat_name VARCHAR NOT NULL,
    value DOUBLE NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, player_id, stat_group, stat_name)
);

CREATE TABLE core.player_matchups (
    game_id VARCHAR NOT NULL,
    off_player_id INTEGER NOT NULL,
    def_player_id INTEGER NOT NULL,
    matchup_seconds DOUBLE,
    partial_possessions DOUBLE,
    points INTEGER,
    fgm INTEGER,
    fga INTEGER,
    fg3m INTEGER,
    fg3a INTEGER,
    ast INTEGER,
    tov INTEGER,
    extra JSON,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, off_player_id, def_player_id)
);

CREATE TABLE core.game_officials (
    game_id VARCHAR NOT NULL,
    official_id INTEGER NOT NULL,
    role VARCHAR,
    full_name VARCHAR NOT NULL,
    jersey_num INTEGER,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, official_id)
);

CREATE TABLE core.player_spells (
    game_id VARCHAR NOT NULL,
    player_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    in_seconds DOUBLE NOT NULL,
    out_seconds DOUBLE NOT NULL,
    points INTEGER,
    point_diff INTEGER,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, player_id, in_seconds)
);

CREATE TABLE ref.officials (
    official_id INTEGER PRIMARY KEY,
    full_name VARCHAR NOT NULL,
    jersey_num INTEGER,
    first_season INTEGER NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE ops.game_loads (
    load_id BIGINT PRIMARY KEY,
    game_id VARCHAR NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    status VARCHAR NOT NULL,
    held_at_step VARCHAR,
    parser_versions JSON NOT NULL,
    file_ids BIGINT[] NOT NULL,
    checks JSON NOT NULL,
    gaps JSON NOT NULL,
    corrections JSON,
    message VARCHAR
);
