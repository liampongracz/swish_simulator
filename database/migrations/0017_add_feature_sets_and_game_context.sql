-- The feature builder's first table, and the first view other components read through.

-- One row per version of the feature definitions. The feature builder adds a row the first time it
-- builds with a registry it hasn't seen. Feature values are Parquet files in the folder the row names,
-- and never tables, so adding a feature never changes the schema.
CREATE TABLE model.feature_sets (
    feature_set_id VARCHAR PRIMARY KEY,
    code_commit VARCHAR,
    description VARCHAR NOT NULL,
    cache_path VARCHAR NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);

-- One row per game with what the schedule says of it: when and where it is played, and how rested
-- each team is and how far it has come. The feature builder reads it, so it holds nothing from the
-- market schema and nothing a game's result adds. Its status is the schedule's newest word, which a
-- program that works at a cutoff must not read for a game that hadn't been played by then.
CREATE VIEW api.game_context AS
SELECT
    games.game_id,
    games.season,
    games.season_type,
    games.is_cup,
    games.game_date,
    games.tip_at,
    games.status,
    games.home_team_id,
    games.away_team_id,
    games.is_neutral_site,
    games.venue_id,
    venues.name AS venue_name,
    venues.city AS venue_city,
    venues.latitude AS venue_latitude,
    venues.longitude AS venue_longitude,
    venues.elevation_ft AS venue_elevation_ft,
    venues.timezone AS venue_timezone,
    home.rest_days AS home_rest_days,
    home.is_back_to_back AS home_is_back_to_back,
    home.travel_miles AS home_travel_miles,
    home.tz_shift_hours AS home_tz_shift_hours,
    away.rest_days AS away_rest_days,
    away.is_back_to_back AS away_is_back_to_back,
    away.travel_miles AS away_travel_miles,
    away.tz_shift_hours AS away_tz_shift_hours
FROM core.games AS games
LEFT JOIN ref.venues AS venues ON venues.venue_id = games.venue_id
LEFT JOIN core.team_games AS home ON home.game_id = games.game_id AND home.team_id = games.home_team_id
LEFT JOIN core.team_games AS away ON away.game_id = games.game_id AND away.team_id = games.away_team_id;
