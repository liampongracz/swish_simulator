-- The tables the odds parser fills.

-- One row per game per saved response from The Odds API that has pre-game prices for it. A game-line
-- response lists every game and makes a snapshot of each, and a props response is of one game. The ID
-- is the response's file ID times 1,000 plus the game's place in the response, so a snapshot keeps
-- its ID when its file is read again.
CREATE TABLE market.odds_snapshots (
    snapshot_id BIGINT PRIMARY KEY,
    game_id VARCHAR NOT NULL,
    market_set VARCHAR NOT NULL,
    event_id VARCHAR NOT NULL,
    requested_at TIMESTAMPTZ NOT NULL,
    snapshot_at TIMESTAMPTZ NOT NULL,
    slot_at TIMESTAMPTZ,
    starts_at TIMESTAMPTZ NOT NULL,
    snapshot_label VARCHAR NOT NULL,
    is_late_close BOOLEAN NOT NULL,
    is_historical BOOLEAN NOT NULL,
    credits_used INTEGER,
    prices INTEGER NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL
);

-- One row per price: a book, a market, a player for a player market, an outcome and a line, within a
-- snapshot. Three seasons hold over 50 million rows, so the table has no index and no columns of its
-- own that say where a row came from: its snapshot says. The loader keeps the key unique.
CREATE TABLE market.odds (
    snapshot_id BIGINT NOT NULL,
    book_key VARCHAR NOT NULL,
    market_key VARCHAR NOT NULL,
    player_id INTEGER,
    player_name VARCHAR,
    book_updated_at TIMESTAMPTZ,
    outcome VARCHAR NOT NULL,
    line DOUBLE,
    price_decimal DOUBLE NOT NULL,
    price_american INTEGER NOT NULL
);
