-- The manual overrides table: what the user tells the model that the data doesn't know yet, such as a
-- game-time decision. The design is in the UI and overrides tab, and its columns are the Database
-- tab's. Its first reader is feature A6, an availability override, in swish.features. The form that
-- writes it comes with the UI.

-- One row per manual override. A saved row is never deleted or changed: a correction withdraws it,
-- which stamps withdrawn_at, and saves a new one, so a run's record points at exactly what it used.
-- A run applies an override that was entered at or before its cutoff, hadn't been withdrawn or
-- expired by then, and isn't a draft.
CREATE TABLE model.overrides (
    override_id BIGINT PRIMARY KEY,
    game_id VARCHAR,
    team_id INTEGER,
    player_id INTEGER,
    override_type VARCHAR NOT NULL,
    value DOUBLE,
    value_text VARCHAR,
    reason VARCHAR NOT NULL,
    entered_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    is_active BOOLEAN NOT NULL,
    withdrawn_at TIMESTAMPTZ,
    source VARCHAR NOT NULL,
    is_draft BOOLEAN NOT NULL
);
