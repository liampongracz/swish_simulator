-- The tables that match the name a source prints for a player to the NBA's ID for him.

-- Another name a source uses for a player: a nickname, a given name or a misspelling. Kept by hand in
-- a seed file. A line is for one source, or for 'all' of them.
CREATE TABLE ref.player_names (
    source VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    player_id INTEGER NOT NULL,
    PRIMARY KEY (source, name)
);

-- One row per name per source: the player it was matched to and how, or no player while the name
-- waits on the review list. The player names builder makes the rows of a source again on each run.
CREATE TABLE ref.id_map (
    entity_type VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    source_id VARCHAR NOT NULL,
    nba_id VARCHAR,
    suggested_nba_id VARCHAR,
    match_method VARCHAR,
    is_verified BOOLEAN NOT NULL,
    PRIMARY KEY (entity_type, source, source_id)
);
