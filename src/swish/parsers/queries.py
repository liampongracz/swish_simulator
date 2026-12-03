"""Every SQL statement the parsers run. The tables themselves are in database/migrations."""

# The work list.

_LISTED_FILES = """
    SELECT file_id, source, endpoint, path, fetched_at, parse_status, parser, parser_version
    FROM ops.source_files
    WHERE (source, endpoint) IN ({kinds})
"""


def listed_files(kinds: int) -> str:
    """The manifest's rows for ``kinds`` pairs of a source and an endpoint."""
    return _LISTED_FILES.format(kinds=", ".join(["(?, ?)"] * kinds))


_MARK_FILES = """
    UPDATE ops.source_files AS file
    SET parse_status = done.status, parse_error = done.note, parser = done.parser,
        parser_version = done.version, parsed_at = done.at
    FROM (
        SELECT marks.file_id, marks.status, marks.note, run.parser, run.version, run.at
        FROM (VALUES {rows}) AS marks (file_id, status, note),
             (SELECT CAST(? AS VARCHAR) AS parser, CAST(? AS INTEGER) AS version,
                     CAST(? AS TIMESTAMPTZ) AS at) AS run
    ) AS done
    WHERE file.file_id = done.file_id
"""
_ONE_MARK = "(CAST(? AS BIGINT), CAST(? AS VARCHAR), CAST(? AS VARCHAR))"


def mark_files(rows: int) -> str:
    """Set the parse status of ``rows`` files. The values are each file's ID, status and note, then
    the parser, its version and the time."""
    return _MARK_FILES.format(rows=", ".join([_ONE_MARK] * rows))


FILE_COUNTS = """
    SELECT source, endpoint, parse_status, parser, parser_version, count(*)
    FROM ops.source_files
    GROUP BY ALL
    ORDER BY ALL
"""

# The seed tables.

TEAMS = "SELECT team_id, home_venue_id FROM ref.teams"

TEAM_NAMES = "SELECT source, name, team_id FROM ref.team_names"

VENUE_NAMES = "SELECT name, city, venue_id FROM ref.venue_names"

VENUES = "SELECT venue_id, latitude, longitude, timezone FROM ref.venues"

# The schedule.

_GAME_COLUMNS = (
    "game_id, season, season_type, is_cup, game_date, tip_at, home_team_id, away_team_id, venue_id, "
    "is_neutral_site, status, home_score, away_score, schedule_known_at, extra, source, source_file_id, "
    "parser_version, loaded_at"
)
GAME_COLUMN_COUNT = 19

# A game the schedule already gave is brought up to date, unless the row is from a newer schedule. The
# periods and the load status are the game parsers' own, and are never touched.
_UPSERT_GAMES = """
    INSERT INTO core.games ({columns})
    VALUES {rows}
    ON CONFLICT (game_id) DO UPDATE SET
        season = excluded.season, season_type = excluded.season_type, is_cup = excluded.is_cup,
        game_date = excluded.game_date, tip_at = excluded.tip_at,
        home_team_id = excluded.home_team_id, away_team_id = excluded.away_team_id,
        venue_id = excluded.venue_id, is_neutral_site = excluded.is_neutral_site,
        status = excluded.status, home_score = excluded.home_score, away_score = excluded.away_score,
        schedule_known_at = excluded.schedule_known_at, extra = excluded.extra,
        source = excluded.source, source_file_id = excluded.source_file_id,
        parser_version = excluded.parser_version, loaded_at = excluded.loaded_at
    WHERE excluded.schedule_known_at >= core.games.schedule_known_at
"""


def _marks(columns: int) -> str:
    return "(" + ", ".join(["?"] * columns) + ")"


def upsert_games(rows: int) -> str:
    return _UPSERT_GAMES.format(columns=_GAME_COLUMNS, rows=", ".join([_marks(GAME_COLUMN_COUNT)] * rows))


# The schedule gives a team's row in a game its two teams and no more. The box score parser fills the
# rest, so a row that is already there keeps what it holds.
_UPSERT_TEAM_GAMES = """
    INSERT INTO core.team_games (
        game_id, team_id, opponent_team_id, is_home, source, source_file_id, parser_version, loaded_at
    )
    VALUES {rows}
    ON CONFLICT (game_id, team_id) DO UPDATE SET
        opponent_team_id = excluded.opponent_team_id, is_home = excluded.is_home
"""


def upsert_team_games(rows: int) -> str:
    return _UPSERT_TEAM_GAMES.format(rows=", ".join([_marks(8)] * rows))


SEASON_GAMES = "SELECT game_id, load_status, schedule_known_at FROM core.games WHERE season = ?"


def delete_games(rows: int) -> str:
    return f"DELETE FROM core.games WHERE game_id IN ({', '.join(['?'] * rows)})"


# A team's row whose game is gone, or whose game now has two other teams.
DELETE_STRAY_TEAM_GAMES = """
    DELETE FROM core.team_games AS line
    WHERE NOT EXISTS (
        SELECT 1 FROM core.games AS game
        WHERE game.game_id = line.game_id AND line.team_id IN (game.home_team_id, game.away_team_id)
    )
"""

# The schedule context.

GAMES_IN_ORDER = """
    SELECT game_id, season, game_date, tip_at, home_team_id, away_team_id, venue_id, status
    FROM core.games
    ORDER BY season, game_date, tip_at NULLS LAST, game_id
"""

TEAM_GAME_CONTEXT = """
    SELECT game_id, team_id, rest_days, is_back_to_back, travel_miles, tz_shift_hours FROM core.team_games
"""

_SET_CONTEXT = """
    UPDATE core.team_games AS line
    SET rest_days = found.rest_days, is_back_to_back = found.is_back_to_back,
        travel_miles = found.travel_miles, tz_shift_hours = found.tz_shift_hours
    FROM (VALUES {rows}) AS found (game_id, team_id, rest_days, is_back_to_back, travel_miles, tz_shift_hours)
    WHERE line.game_id = found.game_id AND line.team_id = found.team_id
"""
_ONE_CONTEXT = (
    "(CAST(? AS VARCHAR), CAST(? AS INTEGER), CAST(? AS INTEGER), CAST(? AS BOOLEAN), "
    "CAST(? AS DOUBLE), CAST(? AS INTEGER))"
)


def set_context(rows: int) -> str:
    return _SET_CONTEXT.format(rows=", ".join([_ONE_CONTEXT] * rows))


# The players.

_PLAYER_COLUMNS = (
    "player_id, full_name, birth_date, height_in, weight_lb, wingspan_in, position, draft_year, "
    "draft_round, draft_pick, first_season, source, source_file_id, parser_version"
)

PLAYERS = f"SELECT {_PLAYER_COLUMNS} FROM ref.players"

_UPSERT_PLAYERS = """
    INSERT INTO ref.players ({columns}, loaded_at)
    VALUES {rows}
    ON CONFLICT (player_id) DO UPDATE SET
        full_name = excluded.full_name, birth_date = excluded.birth_date, height_in = excluded.height_in,
        weight_lb = excluded.weight_lb, wingspan_in = excluded.wingspan_in, position = excluded.position,
        draft_year = excluded.draft_year, draft_round = excluded.draft_round,
        draft_pick = excluded.draft_pick, first_season = excluded.first_season,
        source = excluded.source, source_file_id = excluded.source_file_id,
        parser_version = excluded.parser_version, loaded_at = excluded.loaded_at
"""


def upsert_players(rows: int) -> str:
    return _UPSERT_PLAYERS.format(columns=_PLAYER_COLUMNS, rows=", ".join([_marks(15)] * rows))


DELETE_PLAYER_SEASON = "DELETE FROM ref.player_seasons WHERE season = ?"

_INSERT_PLAYER_SEASONS = """
    INSERT INTO ref.player_seasons (
        player_id, season, age, games, minutes, totals, source, source_file_id, parser_version, loaded_at
    )
    VALUES {rows}
"""


def insert_player_seasons(rows: int) -> str:
    return _INSERT_PLAYER_SEASONS.format(rows=", ".join([_marks(10)] * rows))


# What the tables hold, for `swish parse status`.

GAME_COUNTS = """
    SELECT season, season_type, count(*), count(*) FILTER (WHERE status = 'final'),
           count(*) FILTER (WHERE venue_id IS NULL)
    FROM core.games
    GROUP BY ALL
    ORDER BY season, min(game_date)
"""

PLAYER_COUNTS = "SELECT count(*), count(birth_date), count(wingspan_in) FROM ref.players"

PLAYER_SEASON_COUNTS = "SELECT count(DISTINCT season), count(*) FROM ref.player_seasons"
