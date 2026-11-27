-- Who coached each team when: one row per stretch a head coach was in charge of a team's games.
-- It is loaded from a seed file in database/seeds, kept by hand, because nothing the NBA serves has
-- past coaches: its roster call gives today's coaches only.

CREATE TABLE ref.coach_spells (
    team_id INTEGER NOT NULL,
    team VARCHAR NOT NULL,
    coach VARCHAR NOT NULL,
    from_date DATE NOT NULL,
    to_date DATE,
    is_interim BOOLEAN NOT NULL,
    note VARCHAR,
    checked_on DATE NOT NULL,
    PRIMARY KEY (team_id, from_date)
);
