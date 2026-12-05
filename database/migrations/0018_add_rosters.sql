-- The tables behind a team's roster at a cutoff: the NBA's transaction log, the morning roster pulls,
-- and the spells the rosters builder works out from them, the box score lists and the injury reports.
-- The rules are in docs/decisions/2026-12-01-past-rosters.md and 2026-12-05-building-the-rosters.md.

-- One row per player per move in the NBA's transaction log: a signing, a waiver, a trade, a waiver
-- claim or a change of contract. A trade's rows for picks and cash name no player and are left out.
CREATE TABLE ref.transactions (
    log_group VARCHAR NOT NULL,
    team_id INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    move_date DATE NOT NULL,
    kind VARCHAR NOT NULL,
    from_team_id INTEGER,
    contract_type VARCHAR,
    description VARCHAR NOT NULL,
    known_at TIMESTAMPTZ NOT NULL,
    is_backfill BOOLEAN NOT NULL,
    withdrawn_at TIMESTAMPTZ,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (log_group, team_id, player_id)
);

-- One row per player per live pull of a team's roster.
CREATE TABLE ref.roster_pulls (
    team_id INTEGER NOT NULL,
    known_at TIMESTAMPTZ NOT NULL,
    player_id INTEGER NOT NULL,
    source VARCHAR NOT NULL,
    source_file_id BIGINT NOT NULL,
    parser_version INTEGER NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (team_id, known_at, player_id)
);

-- One row per player per spell on a team under one kind of contract. A player is on a team's roster
-- at a cutoff when known_at is at or before it and end_known_at is null or after it.
CREATE TABLE ref.rosters (
    player_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE,
    joined_date DATE NOT NULL,
    contract_type VARCHAR,
    known_at TIMESTAMPTZ NOT NULL,
    known_from VARCHAR NOT NULL,
    end_known_at TIMESTAMPTZ,
    end_known_from VARCHAR,
    loaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (player_id, team_id, start_date)
);
