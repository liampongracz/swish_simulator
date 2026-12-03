-- What the NBA's daily lineups file said of each team before a game, and who started and who sat in
-- the end.

-- One row per player per version of a team's entry. The file is saved each time it changes, and a
-- team's entry in it changes a few times a day: the expected five in the morning, the active list
-- about 50 minutes before the tip and the confirmed five about 20 minutes before. Each change is a
-- version, known from the time the first copy that shows it was fetched. A version of the type
-- 'actual' is the game's box score, written once the game is loaded.
CREATE TABLE pregame.lineups (
    game_id VARCHAR NOT NULL,
    team_id INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    lineup_type VARCHAR NOT NULL,
    is_starter BOOLEAN,
    is_active BOOLEAN,
    known_at TIMESTAMPTZ NOT NULL,
    is_backfill BOOLEAN NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (game_id, player_id, lineup_type, known_at)
);
