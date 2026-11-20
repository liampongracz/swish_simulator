-- The two lookup tables the odds collector reads its lists from: which books to ask for, and which
-- markets belong to which group. Both are loaded from seed files in database/seeds.

CREATE TABLE market.books (
    book_key VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    region VARCHAR NOT NULL,
    is_sharp BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    is_bettable BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE market.markets (
    market_key VARCHAR PRIMARY KEY,
    scope VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    stat_name VARCHAR,
    settle_rule VARCHAR,
    description VARCHAR NOT NULL,
    collect_group VARCHAR NOT NULL
);
