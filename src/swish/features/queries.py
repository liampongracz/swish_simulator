"""Every SQL statement the feature builder runs.

There are two kinds, and a test holds the line between them.

The first kind is the reader's views, in ``KNOWN_VIEWS``. They are the only statements here that name a
table or a view of the database, and each one lets through only what was known at the cutoff. The
cutoff is a variable of the connection, set by ``swish.features.known.Known``. With no reader open it
is empty, and every view that depends on it gives no rows.

The second kind is everything else: the statements a feature's code runs. They name the reader's
views and nothing else, so no feature can read past the cutoff by mistake.

Float arithmetic is kept out of these statements. DuckDB adds numbers in whatever order its threads
finish, and a sum of fractions can then differ in its last digit from one run to the next. A statement
returns counts and rows in a stated order, and the code that reads it does the arithmetic.
"""

from dataclasses import dataclass

SET_UTC = "SET TimeZone = 'UTC'"

# The reader's two variables: the cutoff itself, and the last Eastern date whose games' results were
# known by then.
SET_CUTOFF = "SET VARIABLE known_cutoff = CAST(? AS TIMESTAMPTZ)"
SET_RESULTS_THROUGH = "SET VARIABLE known_results_through = CAST(? AS DATE)"
CLEAR_CUTOFF = "RESET VARIABLE known_cutoff"
CLEAR_RESULTS_THROUGH = "RESET VARIABLE known_results_through"
OPEN_CUTOFF = "SELECT getvariable('known_cutoff')"


@dataclass(frozen=True)
class KnownView:
    """One view of the reader: its name, what it holds, and the statement that makes it."""

    name: str
    about: str
    sql: str


_SCHEDULE = KnownView(
    "known_schedule",
    "Every game on the schedule: when and where it is played. No result. A game counts as postponed "
    "only once its day has passed.",
    """
    CREATE OR REPLACE TEMP VIEW known_schedule AS
    SELECT
        game_id, season, season_type, is_cup, game_date, tip_at, home_team_id, away_team_id,
        is_neutral_site, venue_id, venue_latitude, venue_longitude, venue_elevation_ft, venue_timezone,
        coalesce(status = 'postponed' AND game_date <= getvariable('known_results_through'), FALSE)
            AS is_postponed
    FROM api.game_context
    """,
)

_TEAM_SCHEDULE = KnownView(
    "known_team_schedule",
    "One row per team per game on the schedule, with how rested the team is and how far it has come.",
    """
    CREATE OR REPLACE TEMP VIEW known_team_schedule AS
    SELECT
        game_id, season, season_type, game_date, tip_at, home_team_id AS team_id,
        away_team_id AS opponent_team_id, TRUE AS is_home, venue_id,
        home_rest_days AS rest_days, home_is_back_to_back AS is_back_to_back,
        home_travel_miles AS travel_miles, home_tz_shift_hours AS tz_shift_hours,
        coalesce(status = 'postponed' AND game_date <= getvariable('known_results_through'), FALSE)
            AS is_postponed
    FROM api.game_context
    UNION ALL
    SELECT
        game_id, season, season_type, game_date, tip_at, away_team_id AS team_id,
        home_team_id AS opponent_team_id, FALSE AS is_home, venue_id,
        away_rest_days AS rest_days, away_is_back_to_back AS is_back_to_back,
        away_travel_miles AS travel_miles, away_tz_shift_hours AS tz_shift_hours,
        coalesce(status = 'postponed' AND game_date <= getvariable('known_results_through'), FALSE)
            AS is_postponed
    FROM api.game_context
    """,
)

_GAMES = KnownView(
    "known_games",
    "The finished games whose results were known: the score, and how much of the game is loaded.",
    """
    CREATE OR REPLACE TEMP VIEW known_games AS
    SELECT
        game_id, season, season_type, is_cup, game_date, tip_at, home_team_id, away_team_id,
        is_neutral_site, venue_id, home_score, away_score, periods, load_status
    FROM core.games
    WHERE status = 'final' AND game_date <= getvariable('known_results_through')
    """,
)

_TEAM_GAMES = KnownView(
    "known_team_games",
    "The team box score of each game in known_games. Its counts are empty until the box score is loaded.",
    """
    CREATE OR REPLACE TEMP VIEW known_team_games AS
    SELECT
        lines.game_id, games.season, games.season_type, games.game_date, lines.team_id,
        lines.opponent_team_id, lines.is_home, lines.points, lines.possessions, lines.fgm, lines.fga,
        lines.fg3m, lines.fg3a, lines.ftm, lines.fta, lines.oreb, lines.dreb, lines.ast, lines.stl,
        lines.blk, lines.tov, lines.pf, lines.team_rebounds, lines.team_turnovers, lines.period_points
    FROM core.team_games AS lines
    JOIN known_games AS games ON games.game_id = lines.game_id
    """,
)

_PLAYER_GAMES = KnownView(
    "known_player_games",
    "The box score line of every player on either team's list in each game in known_games.",
    """
    CREATE OR REPLACE TEMP VIEW known_player_games AS
    SELECT
        lines.game_id, games.season, games.season_type, games.game_date, lines.player_id, lines.team_id,
        lines.is_starter, lines.status, lines.status_reason, lines.seconds, lines.points, lines.fgm,
        lines.fga, lines.fg3m, lines.fg3a, lines.ftm, lines.fta, lines.oreb, lines.dreb, lines.ast,
        lines.stl, lines.blk, lines.tov, lines.pf, lines.plus_minus
    FROM core.player_games AS lines
    JOIN known_games AS games ON games.game_id = lines.game_id
    """,
)

_INJURY_REPORTS = KnownView(
    "known_injury_reports",
    "Every row of every injury report printed at or before the cutoff.",
    """
    CREATE OR REPLACE TEMP VIEW known_injury_reports AS
    SELECT report_at, game_id, team_id, player_id, player_name_raw, status, reason, reason_category
    FROM pregame.injury_reports
    WHERE report_at <= getvariable('known_cutoff')
    """,
)

_LINEUPS = KnownView(
    "known_lineups",
    "Every version of a team's posted lineup known at or before the cutoff, and from a game's tip the "
    "lineup it was played with.",
    """
    CREATE OR REPLACE TEMP VIEW known_lineups AS
    SELECT game_id, team_id, player_id, lineup_type, is_starter, is_active, known_at, is_backfill
    FROM pregame.lineups
    WHERE known_at <= getvariable('known_cutoff')
    """,
)

_ROSTERS = KnownView(
    "known_rosters",
    "Each team's roster as it was known at the cutoff: one row per player, with the contract he is on "
    "and the day he joined. No row says when a spell ends.",
    """
    CREATE OR REPLACE TEMP VIEW known_rosters AS
    SELECT player_id, team_id, start_date, joined_date, contract_type, known_at
    FROM ref.rosters
    WHERE known_at <= getvariable('known_cutoff')
      AND (end_known_at IS NULL OR end_known_at > getvariable('known_cutoff'))
    """,
)

# In the order they are made: a view that reads another comes after it.
KNOWN_VIEWS: tuple[KnownView, ...] = (
    _SCHEDULE,
    _TEAM_SCHEDULE,
    _GAMES,
    _TEAM_GAMES,
    _PLAYER_GAMES,
    _INJURY_REPORTS,
    _LINEUPS,
    _ROSTERS,
)

# The feature sets.

RECORD_FEATURE_SET = """
    INSERT INTO model.feature_sets (feature_set_id, code_commit, description, cache_path, created_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT (feature_set_id) DO NOTHING
"""

# The cache. These run on a connection of their own that holds no database, only the file. A file's
# name can't be passed to COPY as a parameter, so it is written into the statement with its quotes
# doubled. `rows` is the name the cache gives its columns of values.


def _file(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


def write_values(file: str) -> str:
    return f"""
        COPY (
            SELECT
                CAST(game_id AS VARCHAR) AS game_id,
                CAST(cutoff AS TIMESTAMPTZ) AS cutoff,
                CAST(feature AS VARCHAR) AS feature,
                CAST(name AS VARCHAR) AS name,
                CAST(team_id AS INTEGER) AS team_id,
                CAST(player_id AS INTEGER) AS player_id,
                CAST(number AS DOUBLE) AS number,
                CAST(text AS VARCHAR) AS text,
                CAST(sample AS DOUBLE) AS sample
            FROM rows
        ) TO {_file(file)} (FORMAT PARQUET)
    """


READ_VALUES = """
    SELECT feature, name, team_id, player_id, number, text, sample FROM read_parquet(?)
"""

# The builder.

GAME = """
    SELECT
        game_id, season, season_type, game_date, tip_at, home_team_id, away_team_id, venue_id,
        is_neutral_site
    FROM known_schedule
    WHERE game_id = ?
"""

# G1. Each team's rest going into one game, the home team first. The games counted are the team's
# others of the same season, of any kind, that weren't postponed.
REST = """
    SELECT
        this.team_id,
        this.rest_days,
        this.is_back_to_back,
        count(other.game_id) FILTER (WHERE other.game_date >= this.game_date - 3) AS games_last_3_days,
        count(other.game_id) AS games_last_7_days
    FROM known_team_schedule AS this
    LEFT JOIN known_team_schedule AS other
        ON other.team_id = this.team_id
        AND other.season = this.season
        AND NOT other.is_postponed
        AND other.game_date BETWEEN this.game_date - 7 AND this.game_date - 1
    WHERE this.game_id = ?
    GROUP BY this.team_id, this.is_home, this.rest_days, this.is_back_to_back
    ORDER BY this.is_home DESC
"""
