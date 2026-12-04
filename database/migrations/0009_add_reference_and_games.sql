-- The first tables the parsers fill: teams, arenas and codes from seed files, players and their
-- season totals from the reference files, and one row per game and per team in a game from the
-- schedule. Every parsed table carries the four standard columns of the Database schema tab: source,
-- source_file_id, parser_version and loaded_at.

-- Which parser read a file, and when. A file is parsed again once its parser's version is raised.
ALTER TABLE ops.source_files ADD COLUMN parser VARCHAR;
ALTER TABLE ops.source_files ADD COLUMN parser_version INTEGER;
ALTER TABLE ops.source_files ADD COLUMN parsed_at TIMESTAMPTZ;

CREATE TABLE ref.teams (
    team_id INTEGER PRIMARY KEY,
    abbreviation VARCHAR NOT NULL UNIQUE,
    city VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    conference VARCHAR NOT NULL,
    division VARCHAR NOT NULL,
    home_venue_id INTEGER NOT NULL
);

CREATE TABLE ref.team_names (
    source VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    team_id INTEGER NOT NULL,
    PRIMARY KEY (source, name)
);

CREATE TABLE ref.venues (
    venue_id INTEGER PRIMARY KEY,
    name VARCHAR NOT NULL,
    city VARCHAR NOT NULL,
    latitude DOUBLE NOT NULL,
    longitude DOUBLE NOT NULL,
    elevation_ft INTEGER NOT NULL,
    timezone VARCHAR NOT NULL
);

CREATE TABLE ref.venue_names (
    name VARCHAR NOT NULL,
    city VARCHAR NOT NULL,
    venue_id INTEGER NOT NULL,
    nba_arena_id INTEGER,
    PRIMARY KEY (name, city)
);

CREATE TABLE ref.codes (
    code_type VARCHAR NOT NULL,
    code VARCHAR NOT NULL,
    label VARCHAR NOT NULL,
    sort_order INTEGER NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (code_type, code)
);

CREATE TABLE ref.players (
    player_id INTEGER PRIMARY KEY,
    full_name VARCHAR NOT NULL,
    birth_date DATE,
    height_in INTEGER,
    weight_lb INTEGER,
    wingspan_in DOUBLE,
    position VARCHAR,
    draft_year INTEGER,
    draft_round INTEGER,
    draft_pick INTEGER,
    first_season INTEGER,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE ref.player_seasons (
    player_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    age DOUBLE,
    games INTEGER NOT NULL,
    minutes DOUBLE NOT NULL,
    totals JSON NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (player_id, season)
);

CREATE TABLE core.games (
    game_id VARCHAR PRIMARY KEY,
    season INTEGER NOT NULL,
    season_type VARCHAR NOT NULL,
    is_cup BOOLEAN NOT NULL,
    game_date DATE NOT NULL,
    tip_at TIMESTAMPTZ,
    home_team_id INTEGER NOT NULL,
    away_team_id INTEGER NOT NULL,
    venue_id INTEGER,
    is_neutral_site BOOLEAN NOT NULL,
    status VARCHAR NOT NULL,
    home_score INTEGER,
    away_score INTEGER,
    periods INTEGER,
    schedule_known_at TIMESTAMPTZ NOT NULL,
    load_status VARCHAR NOT NULL DEFAULT 'none',
    extra JSON,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE core.team_games (
    game_id VARCHAR NOT NULL,
    team_id INTEGER NOT NULL,
    opponent_team_id INTEGER NOT NULL,
    is_home BOOLEAN NOT NULL,
    points INTEGER,
    possessions INTEGER,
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
    rest_days INTEGER,
    is_back_to_back BOOLEAN,
    travel_miles DOUBLE,
    tz_shift_hours INTEGER,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, team_id)
);
