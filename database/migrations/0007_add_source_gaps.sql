-- The list of known gaps: game files a source doesn't have, or has with something wrong in them.
-- It is loaded from a seed file in database/seeds, which the games collector reads too.

CREATE TABLE ops.source_gaps (
    source VARCHAR NOT NULL,
    endpoint VARCHAR NOT NULL,
    game_id VARCHAR NOT NULL,
    game_date DATE NOT NULL,
    game VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    checked_on DATE NOT NULL,
    PRIMARY KEY (source, endpoint, game_id)
);
