"""Every SQL statement the feature builder runs.

There are three kinds, and tests hold the lines between them.

The first kind is the reader's views, in ``KNOWN_VIEWS``. Each one lets through only what was known at
the cutoff. The cutoff is a variable of the connection, set by ``swish.features.known.Known``. With no
reader open it is empty, and every view that depends on it gives no rows.

The second kind is the statements a feature's code runs. They name the reader's views and nothing
else, so no feature can read past the cutoff by mistake.

The third kind is the leak check's, in ``FORGET`` and below it. They say the cutoff's rule a second
time, table by table, as what a database would not have held yet. They delete, so they run only on a
scratch copy that ``swish.features.leaks`` makes and throws away.

Float arithmetic is kept out of these statements. DuckDB adds numbers in whatever order its threads
finish, and a sum of fractions can then differ in its last digit from one run to the next. A statement
returns counts and rows in a stated order, and the code that reads it does the arithmetic.
"""

from collections.abc import Sequence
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

# I1, I2 and G4. The finished games a fit reads, one row a game, oldest first: the game, its two teams
# and arena, how long it ran, and each team's points and possessions. The parameters are the first and
# last season and the refit day, which the games are before. A game whose possessions weren't counted
# is left out, since a rating is points for each possession.
GAMES_TO_FIT = """
    SELECT
        games.game_id, games.season, games.season_type, games.game_date, games.home_team_id,
        games.away_team_id, games.is_neutral_site, games.venue_id, games.periods,
        home.points, home.possessions, away.points, away.possessions
    FROM known_games AS games
    JOIN known_team_games AS home ON home.game_id = games.game_id AND home.is_home
    JOIN known_team_games AS away ON away.game_id = games.game_id AND NOT away.is_home
    WHERE games.season BETWEEN ? AND ?
        AND games.season_type <> 'preseason'
        AND games.game_date < ?
        AND games.periods >= 4
        AND home.points IS NOT NULL
        AND away.points IS NOT NULL
        AND home.possessions > 0
        AND away.possessions > 0
    ORDER BY games.game_date, games.game_id
"""

# A1. What the latest injury report says of every player on the roster of a team that plays on one
# date. The latest report is the last one printed at or before the cutoff that lists any game of that
# date. A report lists a player, lists his team as not yet submitted, or leaves both out, and a team
# with nobody to list isn't in it at all, so a player it leaves out is not listed and nothing more.
# With no report yet, every player's status is no_report. A row whose name matched no player is passed
# over. The parameter is the date.
INJURY_STATUSES = """
    WITH tonight AS (
        SELECT game_id, home_team_id, away_team_id FROM known_schedule WHERE game_date = ?
    ),
    latest AS (
        SELECT max(report.report_at) AS report_at
        FROM known_injury_reports AS report
        JOIN tonight ON tonight.game_id = report.game_id
    ),
    lines AS (
        SELECT report.game_id, report.team_id, report.player_id, report.status, report.reason_category
        FROM known_injury_reports AS report
        JOIN latest ON latest.report_at = report.report_at
        JOIN tonight ON tonight.game_id = report.game_id
    ),
    unfiled AS (
        SELECT DISTINCT game_id, team_id FROM lines WHERE status = 'not_submitted'
    ),
    listed AS (
        SELECT game_id, team_id, player_id, min(status) AS status, min(reason_category) AS reason_category
        FROM lines
        WHERE status <> 'not_submitted' AND player_id IS NOT NULL
        GROUP BY game_id, team_id, player_id
    )
    SELECT
        tonight.game_id,
        roster.team_id,
        roster.player_id,
        CASE
            WHEN latest.report_at IS NULL THEN 'no_report'
            WHEN listed.status IS NOT NULL THEN listed.status
            WHEN unfiled.team_id IS NOT NULL THEN 'not_submitted'
            ELSE 'not_listed'
        END AS status,
        listed.reason_category,
        latest.report_at
    FROM tonight
    JOIN known_rosters AS roster ON roster.team_id IN (tonight.home_team_id, tonight.away_team_id)
    CROSS JOIN latest
    LEFT JOIN listed
        ON listed.game_id = tonight.game_id
        AND listed.team_id = roster.team_id
        AND listed.player_id = roster.player_id
    LEFT JOIN unfiled ON unfiled.game_id = tonight.game_id AND unfiled.team_id = roster.team_id
    ORDER BY tonight.game_id, roster.team_id, roster.player_id
"""

# A2. The finished games the chance of playing is learned from, oldest first, with each one's date and
# tip. The parameters are the first and last season and the refit day, which the games are before.
GAMES_TO_LEARN_WHO_PLAYED = """
    SELECT game_id, game_date, tip_at
    FROM known_games
    WHERE season BETWEEN ? AND ?
        AND season_type <> 'preseason'
        AND game_date < ?
        AND tip_at IS NOT NULL
    ORDER BY game_date, game_id
"""


def was_available(line: str) -> str:
    """Whether a box score line, under the name ``line``, is of a player who was available: he
    played, or he dressed and sat by the coach's decision. One who dressed and sat for any other
    reason the box score gives, such as an injury, was not. A line with no reason is of a player who
    dressed and never came on, and counts as the coach's decision."""
    return f"""(
        {line}.status = 'played'
        OR ({line}.status = 'dnp_coach' AND coalesce({line}.status_reason ILIKE 'DNP - Coach%', TRUE))
    )"""


# A2. How often a player with each injury status was available. The parameters are three lists of one
# length: a past game, a run, and the moment that run projected the game from. For each of them, every
# player on either team's list in the box score is given the status he had at that moment, worked out
# as INJURY_STATUSES works it out, and counted as available or not. A game's box score lists the
# players who were inactive, so a player on the team who was out is counted. The counts are by run and
# status.
WHO_PLAYED_BY_STATUS = f"""
    WITH asked AS (
        SELECT unnest(?) AS game_id, unnest(?) AS run, unnest(?) AS cutoff
    ),
    past AS (
        SELECT asked.game_id, asked.run, asked.cutoff, games.game_date
        FROM asked
        JOIN known_games AS games ON games.game_id = asked.game_id
    ),
    printed AS (
        SELECT DISTINCT listed.game_date, report.report_at
        FROM known_injury_reports AS report
        JOIN known_games AS listed ON listed.game_id = report.game_id
        WHERE listed.game_date IN (SELECT game_date FROM past)
    ),
    latest AS (
        SELECT past.game_id, past.run, max(printed.report_at) AS report_at
        FROM past
        LEFT JOIN printed ON printed.game_date = past.game_date AND printed.report_at <= past.cutoff
        GROUP BY past.game_id, past.run
    ),
    lines AS (
        SELECT report_at, game_id, team_id, player_id, status
        FROM known_injury_reports
        WHERE game_id IN (SELECT game_id FROM asked)
    ),
    unfiled AS (
        SELECT DISTINCT report_at, game_id, team_id FROM lines WHERE status = 'not_submitted'
    ),
    listed AS (
        SELECT report_at, game_id, team_id, player_id, min(status) AS status
        FROM lines
        WHERE status <> 'not_submitted' AND player_id IS NOT NULL
        GROUP BY report_at, game_id, team_id, player_id
    ),
    each AS (
        SELECT
            latest.run,
            CASE
                WHEN latest.report_at IS NULL THEN 'no_report'
                WHEN listed.status IS NOT NULL THEN listed.status
                WHEN unfiled.team_id IS NOT NULL THEN 'not_submitted'
                ELSE 'not_listed'
            END AS status,
            {was_available("box")} AS was_available
        FROM latest
        JOIN known_player_games AS box ON box.game_id = latest.game_id
        LEFT JOIN listed
            ON listed.report_at = latest.report_at
            AND listed.game_id = box.game_id
            AND listed.team_id = box.team_id
            AND listed.player_id = box.player_id
        LEFT JOIN unfiled
            ON unfiled.report_at = latest.report_at
            AND unfiled.game_id = box.game_id
            AND unfiled.team_id = box.team_id
    )
    SELECT run, status, count(*) AS players, count(*) FILTER (WHERE was_available) AS available
    FROM each
    GROUP BY run, status
    ORDER BY run, status
"""

# The games of one Eastern day that hadn't tipped at the cutoff, in the order they tip.
GAMES_STILL_TO_TIP = """
    SELECT game_id
    FROM known_schedule
    WHERE game_date = ? AND (tip_at IS NULL OR tip_at > ?)
    ORDER BY tip_at, game_id
"""

# The leak check. Everything from here on runs on a scratch copy of the database.

# The check's own two variables: the cutoff, and the last Eastern date whose results were known by it.
SET_FORGET_AFTER = "SET VARIABLE forget_after = CAST(? AS TIMESTAMPTZ)"
SET_FORGET_RESULTS_AFTER = "SET VARIABLE forget_results_after = CAST(? AS DATE)"

_LEARNED_LATER = "> getvariable('forget_after')"
_RESULT_NOT_KNOWN = "game_date > getvariable('forget_results_after')"
_OF_A_LATER_GAME = f"game_id IN (SELECT game_id FROM core.games WHERE {_RESULT_NOT_KNOWN})"
# The columns that say where a row came from and when it was written. No view of the reader has them.
_WRITTEN = ("source", "source_file_id", "parser_version", "loaded_at")


@dataclass(frozen=True)
class Forget:
    """What one table holds that was learned after a cutoff, and how a scratch copy forgets it.

    ``gone`` picks the rows that weren't there yet, which are deleted. ``emptied`` picks the rows that
    were there with less in them: every column outside ``kept`` is emptied, so a column added to the
    table later is forgotten unless someone says it was known. ``put_back`` gives the columns that
    held something else before, each with what it held.
    """

    table: str
    about: str
    gone: str | None = None
    emptied: str | None = None
    kept: tuple[str, ...] = ()
    put_back: tuple[tuple[str, str], ...] = ()


# One rule for each table a view of the reader reads, unless the table is in TIMELESS. The leak check
# stops if a view reads a table that is in neither.
FORGET: tuple[Forget, ...] = (
    Forget(
        "core.games",
        "A game whose result wasn't known yet is on the schedule and not played: no score, no status "
        "but scheduled, nothing loaded.",
        emptied=_RESULT_NOT_KNOWN,
        kept=(
            "game_id",
            "season",
            "season_type",
            "is_cup",
            "game_date",
            "tip_at",
            "home_team_id",
            "away_team_id",
            "venue_id",
            "is_neutral_site",
            "schedule_known_at",
            *_WRITTEN,
        ),
        put_back=(("status", "'scheduled'"), ("load_status", "'none'")),
    ),
    Forget(
        "core.team_games",
        "A team's row of such a game keeps what the schedule gives, its rest and its travel, and has "
        "no box score.",
        emptied=_OF_A_LATER_GAME,
        kept=(
            "game_id",
            "team_id",
            "opponent_team_id",
            "is_home",
            "rest_days",
            "is_back_to_back",
            "travel_miles",
            "tz_shift_hours",
            *_WRITTEN,
        ),
    ),
    Forget("core.player_games", "No player has a line in such a game.", gone=_OF_A_LATER_GAME),
    Forget(
        "pregame.injury_reports",
        "A report printed after the cutoff wasn't printed yet.",
        gone=f"report_at {_LEARNED_LATER}",
    ),
    Forget(
        "pregame.lineups",
        "A lineup posted after the cutoff wasn't posted yet, and nor was the one a later game was "
        "played with.",
        gone=f"known_at {_LEARNED_LATER}",
    ),
    Forget(
        "ref.rosters",
        "A spell whose start was learned after the cutoff wasn't known, and one whose end was learned "
        "after it was still open.",
        gone=f"known_at {_LEARNED_LATER}",
        emptied=f"end_known_at {_LEARNED_LATER}",
        kept=(
            "player_id",
            "team_id",
            "start_date",
            "joined_date",
            "contract_type",
            "known_at",
            "known_from",
            "loaded_at",
        ),
    ),
)

# The tables a view of the reader may read that learn nothing as the days pass, each with the reason.
TIMELESS: dict[str, str] = {
    "ref.venues": "An arena, and where it stands.",
}

# Every view of the database with the statement that made it, the reader's own among them.
VIEWS_AND_THEIR_STATEMENTS = """
    SELECT table_schema, table_name, view_definition
    FROM information_schema.views
    WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
    ORDER BY table_schema, table_name
"""

COLUMNS_OF = """
    SELECT column_name
    FROM information_schema.columns
    WHERE table_schema = ? AND table_name = ?
    ORDER BY ordinal_position
"""

# The odds tables are found by their schema and never by name, so nothing here names one. The models'
# side of the wall names no table of the market, and tests/test_market_wall.py holds that.
ODDS_TABLES = """
    SELECT table_schema, table_name
    FROM information_schema.tables
    WHERE table_schema = 'market' AND table_type = 'BASE TABLE'
    ORDER BY table_name
"""


def empty_table(schema: str, table: str) -> str:
    return f'DELETE FROM "{schema}"."{table}"'


def forget_rows(rule: Forget) -> str:
    return f"DELETE FROM {rule.table} WHERE {rule.gone}"


def empty_columns(rule: Forget, columns: Sequence[str]) -> str:
    """Empty every column of the picked rows but the kept ones. ``columns`` is all the table has. A
    row with nothing to forget is left alone, so the count that comes back is of rows that changed."""
    put_back = dict(rule.put_back)
    emptied = [column for column in columns if column not in put_back and column not in rule.kept]
    changes = [f"{column} = {was}" for column, was in put_back.items()]
    changes += [f"{column} = NULL" for column in emptied]
    holds = [f"{column} IS DISTINCT FROM {was}" for column, was in put_back.items()]
    holds += [f"{column} IS NOT NULL" for column in emptied]
    return f"UPDATE {rule.table} SET {', '.join(changes)} WHERE ({rule.emptied}) AND ({' OR '.join(holds)})"
