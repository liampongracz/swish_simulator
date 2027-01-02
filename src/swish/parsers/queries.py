"""Every SQL statement the parsers run. The tables themselves are in database/migrations."""

# The work list.

# Whether a file waits for the schedule. It was read, it lists a game that isn't in core.games and may
# still be put there, and no schedule has been loaded since, so that reading it again would find what it
# found before. The value is the earliest time such a file can have been fetched: an older one is read a
# last time and marked.
_WAITS = """coalesce(
        parse_status = 'pending' AND fetched_at >= ?
        AND parsed_at >= (SELECT max(loaded_at) FROM core.games),
        false)"""

_LISTED_FILES = f"""
    SELECT file_id, source, endpoint, path, fetched_at, parse_status, parser, parser_version, game_id,
           game_date, is_backfill, {_WAITS}
    FROM ops.source_files
    WHERE (source, endpoint) IN ({{kinds}})
"""


def listed_files(kinds: int) -> str:
    """The manifest's rows for ``kinds`` pairs of a source and an endpoint. The values are the earliest
    fetch time of a file that waits for the schedule, then the pairs."""
    return _LISTED_FILES.format(kinds=", ".join(["(?, ?)"] * kinds))


# Where some files stand now. The values are the earliest fetch time of a file that waits for the
# schedule, then the files.
FILES_NOW = f"""
    SELECT file_id, parse_status, {_WAITS}, parser, parser_version
    FROM ops.source_files
    WHERE file_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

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


_DUE_FILES = f"""
    SELECT count(*)
    FROM ops.source_files
    WHERE (source, endpoint) IN ({{kinds}})
      AND ((parse_status = 'pending' AND NOT {_WAITS})
           OR (parser = ? AND coalesce(parser_version, 0) < ?))
"""


def due_files(kinds: int) -> str:
    """How many files of ``kinds`` pairs of a source and an endpoint a parser still has to read. The
    values are the pairs, the earliest fetch time of a file that waits for the schedule, then the parser
    and its version."""
    return _DUE_FILES.format(kinds=", ".join(["(?, ?)"] * kinds))


# The full rebuild.

# Every table of the schemas that are built from the archive and the seed files.
# The pricer, not a parser, fills market.consensus and market.consensus_reads, from market.odds. A
# snapshot keeps its ID when its file is read again, so the rebuild leaves them be, and `swish pricer
# consensus --all` reads them again.
BUILT_TABLES = """
    SELECT schema_name, table_name
    FROM duckdb_tables()
    WHERE database_name = current_database() AND NOT internal
      AND schema_name IN ('ref', 'core', 'pregame', 'market')
      AND NOT (schema_name = 'market' AND table_name IN ('consensus', 'consensus_reads'))
    ORDER BY schema_name, table_name
"""

TABLE_COLUMNS = """
    SELECT column_name
    FROM duckdb_columns()
    WHERE database_name = current_database() AND schema_name = ? AND table_name = ?
    ORDER BY column_index
"""


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def table_fingerprint(schema: str, table: str, columns: list[str]) -> str:
    """How many rows a table has, a number worked out from every value in the given columns, and then
    one number for each column, worked out from its values alone. Two tables with the same rows give
    the same numbers, whatever order the rows are in. A column's number changes when its values do,
    and not when the same values are on other rows."""
    names = ", ".join(_quoted(column) for column in columns)
    each = "".join(f", CAST(sum(hash({_quoted(column)})) AS VARCHAR)" for column in columns)
    return (
        f"SELECT count(*), CAST(bit_xor(hash(each_row)) AS VARCHAR){each} "
        f"FROM (SELECT {names} FROM {_quoted(schema)}.{_quoted(table)}) AS each_row"
    )


def delete_rows(schema: str, table: str) -> str:
    return f"DELETE FROM {_quoted(schema)}.{_quoted(table)}"


# Put every file a parser has read, skipped or failed on back on its work list. A file a collector's
# check turned down has no parser, and stays skipped.
RESET_MARKS = """
    UPDATE ops.source_files
    SET parse_status = 'pending', parse_error = NULL, parser = NULL, parser_version = NULL, parsed_at = NULL
    WHERE parser IS NOT NULL
"""

# How many files stand where, by kind: their status, the parser that read them last and its version,
# whether they wait for the schedule, and how many of them were fetched before a moment.
FILE_STANDING = f"""
    SELECT source, endpoint, parse_status, parser, parser_version, {_WAITS} AS waits, count(*),
           count(*) FILTER (WHERE fetched_at < ?)
    FROM ops.source_files
    GROUP BY ALL
    ORDER BY ALL
"""

# By parser: the files fetched since a moment that couldn't be read, with the newest and its error.
FAILED_LATELY = """
    SELECT parser, count(*), arg_max(path, fetched_at), arg_max(parse_error, fetched_at)
    FROM ops.source_files
    WHERE parse_status = 'failed' AND parser IS NOT NULL AND fetched_at >= ?
    GROUP BY parser
    ORDER BY parser
"""

# Every game whose newest load is held, and whether it became so since a moment: whether the first load
# held since its last full one, or ever when it never had one, is from after it.
HELD_SINCE = """
    SELECT game.game_id, game.game_date, load.held_at_step, load.message,
           (SELECT min(started_at) FROM ops.game_loads AS first
            WHERE first.game_id = load.game_id
              AND first.load_id > coalesce(
                  (SELECT max(load_id) FROM ops.game_loads AS good
                   WHERE good.game_id = load.game_id AND good.held_at_step IS NULL), 0)) >= ?
    FROM ops.game_loads AS load
    JOIN core.games AS game USING (game_id)
    WHERE load.held_at_step IS NOT NULL
      AND load.load_id = (SELECT max(load_id) FROM ops.game_loads AS other WHERE other.game_id = load.game_id)
    ORDER BY game.game_date, game.game_id
"""

# Games whose newest load since a moment went through in full.
LOADED_SINCE = """
    SELECT count(*)
    FROM ops.game_loads AS load
    WHERE load.held_at_step IS NULL AND load.started_at >= ?
      AND load.load_id = (SELECT max(load_id) FROM ops.game_loads AS other WHERE other.game_id = load.game_id)
"""

# Final games played before a day that no load has tried, leaving the preseason out.
NOT_TRIED_BEFORE = """
    SELECT count(*)
    FROM core.games AS game
    WHERE game.status = 'final' AND game.season_type <> 'preseason' AND game.game_date < ?
      AND NOT EXISTS (SELECT 1 FROM ops.game_loads AS load WHERE load.game_id = game.game_id)
"""

ANY_GAME = "SELECT count(*) FROM (SELECT 1 FROM core.games LIMIT 1)"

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


# The newest schedule each season's games come from: the file, and when it was fetched.
NEWEST_SCHEDULES = """
    SELECT season, arg_max(source_file_id, schedule_known_at), max(schedule_known_at)
    FROM core.games
    GROUP BY season
"""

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


# The games: box scores and spells.

GAPS = "SELECT source, endpoint, game_id, kind FROM ops.source_gaps"

ARENAS = "SELECT nba_arena_id, venue_id FROM ref.venue_names WHERE nba_arena_id IS NOT NULL"

GAMES_TO_LOAD = """
    SELECT game_id, season, game_date, home_team_id, away_team_id, venue_id, home_score, away_score
    FROM core.games
"""

# What the list of known gaps said of each game the last time it was loaded.
LAST_GAPS = "SELECT game_id, arg_max(gaps, load_id) FROM ops.game_loads GROUP BY game_id"

# What each game's last load logged as put on its actions: the NBA's later fixes and the lines of the
# corrections file.
# arg_max would pass over a newest load that logged nothing.
LAST_CORRECTIONS = """
    SELECT game_id, corrections
    FROM ops.game_loads AS load
    WHERE load_id = (SELECT max(load_id) FROM ops.game_loads AS other WHERE other.game_id = load.game_id)
"""

NEXT_LOAD_ID = "SELECT coalesce(max(load_id), 0) + 1 FROM ops.game_loads"

_STANDARD = ("source VARCHAR", "source_file_id BIGINT", "parser_version INTEGER", "loaded_at TIMESTAMPTZ")
_BOX_COUNTS = (
    "points",
    "fgm",
    "fga",
    "fg3m",
    "fg3a",
    "ftm",
    "fta",
    "oreb",
    "dreb",
    "ast",
    "stl",
    "blk",
    "tov",
    "pf",
)
_MATCHUP_COUNTS = ("points", "fgm", "fga", "fg3m", "fg3a", "ast", "tov")
_COUNTS = tuple(f"{name} INTEGER" for name in _BOX_COUNTS)


def _insert_lists(table: str, columns: tuple[str, ...]) -> str:
    """One statement that inserts any number of rows: each value is a list with one entry a row."""
    names = ", ".join(column.split()[0] for column in columns)
    lists = ", ".join(f"unnest(CAST(? AS {column.split()[1]}[]))" for column in columns)
    return f"INSERT INTO {table} ({names}) SELECT {lists}"


# The tables that hold one game's box score rows, each replaced whole when the game is loaded.
GAME_TABLES = (
    "core.player_games",
    "core.player_game_stats",
    "core.player_matchups",
    "core.game_officials",
    "core.player_spells",
)


# The tables that hold one game's actions, possessions, chances and stints. They are replaced whole
# when the game passes the box score test, and keep what they have when it doesn't.
EVENT_TABLES = (
    "core.events",
    "core.possessions",
    "core.chances",
    "core.stints",
    "core.stint_players",
)


def delete_game_rows(table: str) -> str:
    if table not in GAME_TABLES + EVENT_TABLES:
        raise ValueError(f"{table} is not one of a game's tables.")
    return f"DELETE FROM {table} WHERE game_id = ?"


# How a game is loaded so far: full, box_only, or nothing.
LOAD_STATUS = "SELECT load_status FROM core.games WHERE game_id = ?"


INSERT_PLAYER_GAMES = _insert_lists(
    "core.player_games",
    (
        "game_id VARCHAR",
        "player_id INTEGER",
        "team_id INTEGER",
        "is_starter BOOLEAN",
        "status VARCHAR",
        "status_reason VARCHAR",
        "seconds INTEGER",
        *_COUNTS,
        "plus_minus INTEGER",
        *_STANDARD,
    ),
)

INSERT_PLAYER_GAME_STATS = _insert_lists(
    "core.player_game_stats",
    (
        "game_id VARCHAR",
        "player_id INTEGER",
        "stat_group VARCHAR",
        "stat_name VARCHAR",
        "value DOUBLE",
        *_STANDARD,
    ),
)

INSERT_PLAYER_MATCHUPS = _insert_lists(
    "core.player_matchups",
    (
        "game_id VARCHAR",
        "off_player_id INTEGER",
        "def_player_id INTEGER",
        "matchup_seconds DOUBLE",
        "partial_possessions DOUBLE",
        *(f"{name} INTEGER" for name in _MATCHUP_COUNTS),
        "extra JSON",
        *_STANDARD,
    ),
)

INSERT_GAME_OFFICIALS = _insert_lists(
    "core.game_officials",
    ("game_id VARCHAR", "official_id INTEGER", "full_name VARCHAR", "jersey_num INTEGER", *_STANDARD),
)

INSERT_PLAYER_SPELLS = _insert_lists(
    "core.player_spells",
    (
        "game_id VARCHAR",
        "player_id INTEGER",
        "team_id INTEGER",
        "in_seconds DOUBLE",
        "out_seconds DOUBLE",
        "points INTEGER",
        "point_diff INTEGER",
        *_STANDARD,
    ),
)

INSERT_EVENTS = _insert_lists(
    "core.events",
    (
        "game_id VARCHAR",
        "action_number INTEGER",
        "order_number INTEGER",
        "period INTEGER",
        "clock_seconds DOUBLE",
        "elapsed_seconds DOUBLE",
        "wall_clock_at TIMESTAMPTZ",
        "team_id INTEGER",
        "action_type VARCHAR",
        "sub_type VARCHAR",
        "qualifiers VARCHAR[]",
        "player_id INTEGER",
        "assist_player_id INTEGER",
        "block_player_id INTEGER",
        "steal_player_id INTEGER",
        "foul_drawn_player_id INTEGER",
        "official_id INTEGER",
        "x_ft DOUBLE",
        "y_ft DOUBLE",
        "area VARCHAR",
        "shot_distance_ft DOUBLE",
        "shot_value INTEGER",
        "is_made BOOLEAN",
        "home_score INTEGER",
        "away_score INTEGER",
        "possession_id VARCHAR",
        "stint_id VARCHAR",
        "description VARCHAR",
        "extra JSON",
        *_STANDARD,
    ),
)

INSERT_POSSESSIONS = _insert_lists(
    "core.possessions",
    (
        "possession_id VARCHAR",
        "game_id VARCHAR",
        "stint_id VARCHAR",
        "period INTEGER",
        "start_seconds DOUBLE",
        "end_seconds DOUBLE",
        "offense_team_id INTEGER",
        "defense_team_id INTEGER",
        "start_type VARCHAR",
        "end_type VARCHAR",
        "points INTEGER",
        "fga INTEGER",
        "fg3a INTEGER",
        "fta INTEGER",
        "oreb INTEGER",
        "tov INTEGER",
        "start_margin INTEGER",
        "is_defense_in_bonus BOOLEAN",
        *_STANDARD,
    ),
)

INSERT_CHANCES = _insert_lists(
    "core.chances",
    (
        "chance_id VARCHAR",
        "possession_id VARCHAR",
        "game_id VARCHAR",
        "stint_id VARCHAR",
        "seq INTEGER",
        "start_seconds DOUBLE",
        "end_seconds DOUBLE",
        "start_type VARCHAR",
        "end_type VARCHAR",
        "player_id INTEGER",
        "zone VARCHAR",
        "shot_value INTEGER",
        "is_made BOOLEAN",
        "is_shooting_foul BOOLEAN",
        "turnover_type VARCHAR",
        "assist_player_id INTEGER",
        "block_player_id INTEGER",
        "steal_player_id INTEGER",
        "foul_player_id INTEGER",
        "other_foul_actions INTEGER[]",
        "fta INTEGER",
        "ftm INTEGER",
        "rebound_type VARCHAR",
        "rebound_player_id INTEGER",
        "is_sub_during_fts BOOLEAN",
        "is_heave BOOLEAN",
        *_STANDARD,
    ),
)

INSERT_STINTS = _insert_lists(
    "core.stints",
    (
        "stint_id VARCHAR",
        "game_id VARCHAR",
        "seq INTEGER",
        "start_seconds DOUBLE",
        "end_seconds DOUBLE",
        "home_player_ids INTEGER[]",
        "away_player_ids INTEGER[]",
        "home_lineup_key VARCHAR",
        "away_lineup_key VARCHAR",
        "home_possessions INTEGER",
        "away_possessions INTEGER",
        "home_points INTEGER",
        "away_points INTEGER",
        "start_margin INTEGER",
        *_STANDARD,
    ),
)

INSERT_STINT_PLAYERS = _insert_lists(
    "core.stint_players",
    (
        "stint_id VARCHAR",
        "game_id VARCHAR",
        "player_id INTEGER",
        "team_id INTEGER",
        "is_home BOOLEAN",
        *_STANDARD,
    ),
)

# The team's own line. The row is the schedule parser's, and the schedule context stays as it is.
SET_TEAM_LINE = """
    UPDATE core.team_games
    SET points = ?, fgm = ?, fga = ?, fg3m = ?, fg3a = ?, ftm = ?, fta = ?, oreb = ?, dreb = ?, ast = ?,
        stl = ?, blk = ?, tov = ?, pf = ?, team_rebounds = ?, team_turnovers = ?, period_points = ?,
        source = ?, source_file_id = ?, parser_version = ?, loaded_at = ?
    WHERE game_id = ? AND team_id = ?
"""

# Each team's possessions in one game, counted from the game's possessions just written. The
# parameters are the game, twice. A game whose events aren't loaded keeps the count it had, or none.
COUNT_TEAM_POSSESSIONS = """
    UPDATE core.team_games AS line
    SET possessions = counted.possessions
    FROM (
        SELECT offense_team_id AS team_id, count(*) AS possessions
        FROM core.possessions
        WHERE game_id = ?
        GROUP BY offense_team_id
    ) AS counted
    WHERE line.game_id = ? AND line.team_id = counted.team_id
"""

# A game whose events were loaded before keeps them when a later load is held, so it stays full.
SET_GAME_FACTS = """
    UPDATE core.games
    SET periods = ?, attendance = ?, duration_minutes = ?,
        load_status = CASE WHEN load_status = 'full' THEN 'full' ELSE ? END
    WHERE game_id = ?
"""

INSERT_GAME_LOAD = """
    INSERT INTO ops.game_loads (
        load_id, game_id, started_at, status, held_at_step, parser_versions, file_ids, checks, gaps,
        corrections, message
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# The officials: each one's name and number as of his newest game, and the first season he is seen in.
DELETE_OFFICIALS = "DELETE FROM ref.officials"

INSERT_OFFICIALS = """
    INSERT INTO ref.officials (
        official_id, full_name, jersey_num, first_season, source, source_file_id, parser_version, loaded_at
    )
    SELECT official.official_id,
           arg_max(official.full_name, (game.game_date, game.game_id)),
           arg_max(official.jersey_num, (game.game_date, game.game_id)),
           min(game.season),
           arg_max(official.source, (game.game_date, game.game_id)),
           arg_max(official.source_file_id, (game.game_date, game.game_id)),
           arg_max(official.parser_version, (game.game_date, game.game_id)),
           arg_max(official.loaded_at, (game.game_date, game.game_id))
    FROM core.game_officials AS official
    JOIN core.games AS game USING (game_id)
    GROUP BY official.official_id
"""

OFFICIAL_COUNT = "SELECT count(*) FROM ref.officials"

# The officials of loaded games that ref.officials doesn't have.
OFFICIALS_LEFT_OUT = """
    SELECT count(DISTINCT official_id)
    FROM core.game_officials
    WHERE official_id NOT IN (SELECT official_id FROM ref.officials)
"""

# The referee assignments.

OFFICIALS = "SELECT official_id, full_name, jersey_num FROM ref.officials"

# A page's rows are replaced whole when the page is read again.
DELETE_REFEREE_PAGES = """
    DELETE FROM pregame.referee_assignments
    WHERE NOT is_backfill AND source_file_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

INSERT_REFEREE_ASSIGNMENTS = _insert_lists(
    "pregame.referee_assignments",
    (
        "game_id VARCHAR",
        "official_id INTEGER",
        "official_name_raw VARCHAR",
        "jersey_num INTEGER",
        "role VARCHAR",
        "known_at TIMESTAMPTZ",
        "is_backfill BOOLEAN",
        *_STANDARD,
    ),
)

# The officials a page named that no official in ref.officials was matched to.
UNMATCHED_REFEREES = """
    SELECT DISTINCT official_name_raw, jersey_num
    FROM pregame.referee_assignments
    WHERE official_id IS NULL
"""

SET_REFEREE = """
    UPDATE pregame.referee_assignments
    SET official_id = ?
    WHERE official_id IS NULL AND official_name_raw = ? AND jersey_num IS NOT DISTINCT FROM ?
"""

DELETE_REFEREE_BACKFILL = "DELETE FROM pregame.referee_assignments WHERE is_backfill"

# The officials of every game that no saved page lists, from its box score.
GAMES_WITH_NO_REFEREE_PAGE = """
    SELECT official.game_id, official.official_id, official.full_name, official.jersey_num,
           game.game_date, official.source, official.source_file_id
    FROM core.game_officials AS official
    JOIN core.games AS game USING (game_id)
    WHERE NOT EXISTS (
        SELECT 1 FROM pregame.referee_assignments AS page
        WHERE page.game_id = official.game_id AND NOT page.is_backfill
    )
"""

REFEREE_COUNTS = """
    SELECT count(DISTINCT game_id) FILTER (WHERE NOT is_backfill),
           count(DISTINCT game_id) FILTER (WHERE is_backfill),
           count(DISTINCT official_name_raw) FILTER (WHERE official_id IS NULL)
    FROM pregame.referee_assignments
"""

# The lineups.

# What a lineups file's games are checked against: each game's two teams and its tip.
GAMES_BY_ID = "SELECT game_id, game_date, home_team_id, away_team_id, tip_at FROM core.games"

# The file's rows written from the given copies. The box score's rows are the builder's.
DELETE_LINEUPS_OF_FILES = """
    DELETE FROM pregame.lineups
    WHERE lineup_type <> 'actual' AND source_file_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

INSERT_LINEUPS = _insert_lists(
    "pregame.lineups",
    (
        "game_id VARCHAR",
        "team_id INTEGER",
        "player_id INTEGER",
        "lineup_type VARCHAR",
        "is_starter BOOLEAN",
        "is_active BOOLEAN",
        "known_at TIMESTAMPTZ",
        "is_backfill BOOLEAN",
        *_STANDARD,
    ),
)

# The games whose box score is loaded and whose actual lineup is missing, older than the box score, by an
# older version of the parser, or dated by another tip than the schedule has now. The parameter is the
# version. A game with no tip time has its lineup dated at the end of its day, Eastern.
ACTUAL_LINEUPS_DUE = """
    SELECT box.game_id
    FROM (SELECT game_id, max(loaded_at) AS loaded_at FROM core.player_games GROUP BY game_id) AS box
    JOIN core.games AS game USING (game_id)
    LEFT JOIN (
        SELECT game_id, max(loaded_at) AS loaded_at, min(parser_version) AS parser_version,
               min(known_at) AS known_at
        FROM pregame.lineups
        WHERE lineup_type = 'actual'
        GROUP BY game_id
    ) AS actual USING (game_id)
    WHERE actual.loaded_at IS NULL
       OR actual.loaded_at < box.loaded_at
       OR actual.parser_version < ?
       OR actual.known_at <> coalesce(
              game.tip_at, CAST(game.game_date + 1 AS TIMESTAMP) AT TIME ZONE 'America/New_York')
"""

# Actual lineups of the given games, and of any game whose box score is no longer loaded.
DELETE_ACTUAL_LINEUPS = """
    DELETE FROM pregame.lineups
    WHERE lineup_type = 'actual'
      AND (game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))
           OR game_id NOT IN (SELECT game_id FROM core.player_games))
"""

BOX_SCORE_LINEUPS = """
    SELECT player.game_id, player.team_id, player.player_id, player.is_starter, player.status,
           game.tip_at, game.game_date, player.source, player.source_file_id
    FROM core.player_games AS player
    JOIN core.games AS game USING (game_id)
    WHERE player.game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))
"""

# The recovered lineups: a confirmed five and active list written from a game's box score, for a team
# whose own was never caught before the tip. They are the confirmed rows that aren't the file's, and
# the first parameter of each statement here is the file's source.

# The teams whose confirmed five the file has from before the tip: one version with five starters.
_POSTED_FIVES = """
        SELECT DISTINCT lineup.game_id, lineup.team_id
        FROM pregame.lineups AS lineup
        JOIN core.games AS game USING (game_id)
        WHERE lineup.lineup_type = 'confirmed' AND lineup.source = $1 AND lineup.is_starter
          AND lineup.known_at < game.tip_at
        GROUP BY lineup.game_id, lineup.team_id, lineup.known_at
        HAVING count(*) = 5
"""

# The teams with one due: the game's box score is loaded and has a tip time, the file has no
# confirmed five of the team's from before the tip, and the team's recovered lineup is missing, older
# than the box score, by an older version of the parser ($2), or dated by another tip than the schedule
# has now, which is $3 before the tip.
RECOVERED_LINEUPS_DUE = f"""
    WITH posted AS ({_POSTED_FIVES}),
    recovered AS (
        SELECT game_id, team_id, max(loaded_at) AS loaded_at, min(parser_version) AS parser_version,
               min(known_at) AS known_at
        FROM pregame.lineups
        WHERE lineup_type = 'confirmed' AND source <> $1
        GROUP BY ALL
    ),
    box AS (
        SELECT game_id, team_id, max(loaded_at) AS loaded_at
        FROM core.player_games
        GROUP BY ALL
    )
    SELECT box.game_id, box.team_id
    FROM box
    JOIN core.games AS game USING (game_id)
    LEFT JOIN posted USING (game_id, team_id)
    LEFT JOIN recovered USING (game_id, team_id)
    WHERE game.tip_at IS NOT NULL
      AND posted.game_id IS NULL
      AND (recovered.loaded_at IS NULL
           OR recovered.loaded_at < box.loaded_at
           OR recovered.parser_version < $2
           OR recovered.known_at <> game.tip_at - $3)
    ORDER BY box.game_id, box.team_id
"""

# The recovered lineups that no longer stand: those of the teams given, as two lists of one length,
# which are about to be written again; those of a game whose box score is no longer loaded, or that has
# no tip time any more; and those of a team whose confirmed five the file has from before the tip after
# all.
DELETE_RECOVERED_LINEUPS = f"""
    DELETE FROM pregame.lineups AS recovered
    WHERE recovered.lineup_type = 'confirmed' AND recovered.source <> $1
      AND (
        (recovered.game_id, recovered.team_id) IN (
            SELECT (unnest(CAST($2 AS VARCHAR[])), unnest(CAST($3 AS INTEGER[])))
        )
        OR recovered.game_id NOT IN (SELECT game_id FROM core.player_games)
        OR recovered.game_id IN (SELECT game_id FROM core.games WHERE tip_at IS NULL)
        OR (recovered.game_id, recovered.team_id) IN (
            SELECT (posted.game_id, posted.team_id) FROM ({_POSTED_FIVES}) AS posted
        )
      )
"""

# The confirmed lineups of the games given that are dated before the tip by rule: the recovered ones, and
# those of a backfilled copy. The file's loader takes them out before it writes a backfilled copy's rows,
# which are dated the same.
DELETE_BACKFILLED_LINEUPS_OF_GAMES = """
    DELETE FROM pregame.lineups
    WHERE lineup_type = 'confirmed' AND is_backfill
      AND game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))
"""

# Games with each kind of lineup, the confirmed ones the file's and then the recovered, and the
# table's rows. The parameter is the file's source.
LINEUP_COUNTS = """
    SELECT count(DISTINCT game_id) FILTER (WHERE lineup_type = 'expected'),
           count(DISTINCT game_id) FILTER (WHERE lineup_type = 'confirmed' AND source = $1),
           count(DISTINCT game_id) FILTER (WHERE lineup_type = 'confirmed' AND source <> $1),
           count(DISTINCT game_id) FILTER (WHERE lineup_type = 'actual'),
           count(*)
    FROM pregame.lineups
"""

# The odds.

BOOKS = "SELECT book_key FROM market.books"
MARKETS = "SELECT market_key, settle_rule, scope FROM market.markets"

# When each game really started: the time of the first period's start in the play-by-play, or of its
# earliest action where the start has no time. A time more than half an hour before the game was
# listed to tip is a mistake in the feed and is left out.
REAL_TIPS = """
    SELECT game_id, tipped_at
    FROM (
        SELECT game_id,
               coalesce(
                   min(wall_clock_at) FILTER (WHERE action_type = 'period' AND sub_type = 'start'),
                   min(wall_clock_at)
               ) AS tipped_at
        FROM core.events
        WHERE period = 1
        GROUP BY game_id
    ) AS tip
    JOIN core.games AS game USING (game_id)
    WHERE tip.tipped_at IS NOT NULL
      AND (game.tip_at IS NULL OR tip.tipped_at >= game.tip_at - INTERVAL 30 MINUTE)
"""

# How many snapshots the given files have rows for.
SNAPSHOTS_OF_FILES = """
    SELECT count(*) FROM market.odds_snapshots WHERE source_file_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

# A snapshot's ID is its file's ID times 1,000 plus the game's place, so one range holds every price
# of a run of files, and the table's row groups outside it are never read.
DELETE_ODDS_OF_FILES = """
    DELETE FROM market.odds
    WHERE snapshot_id BETWEEN ? AND ?
      AND snapshot_id // 1000 IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

DELETE_SNAPSHOTS_OF_FILES = """
    DELETE FROM market.odds_snapshots WHERE source_file_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

INSERT_ODDS_SNAPSHOTS = _insert_lists(
    "market.odds_snapshots",
    (
        "snapshot_id BIGINT",
        "game_id VARCHAR",
        "market_set VARCHAR",
        "event_id VARCHAR",
        "requested_at TIMESTAMPTZ",
        "snapshot_at TIMESTAMPTZ",
        "slot_at TIMESTAMPTZ",
        "starts_at TIMESTAMPTZ",
        "snapshot_label VARCHAR",
        "is_late_close BOOLEAN",
        "is_historical BOOLEAN",
        "credits_used INTEGER",
        "prices INTEGER",
        *_STANDARD,
    ),
)

INSERT_ODDS = _insert_lists(
    "market.odds",
    (
        "snapshot_id BIGINT",
        "book_key VARCHAR",
        "market_key VARCHAR",
        "player_name VARCHAR",
        "book_updated_at TIMESTAMPTZ",
        "outcome VARCHAR",
        "line DOUBLE",
        "price_decimal DOUBLE",
        "price_american INTEGER",
    ),
)

# Snapshots taken at or after their game's real tip, which holds in-play prices.
SNAPSHOTS_IN_PLAY = f"""
    SELECT snapshot.snapshot_id, snapshot.game_id
    FROM market.odds_snapshots AS snapshot
    JOIN ({REAL_TIPS}) AS tip USING (game_id)
    WHERE snapshot.snapshot_at >= tip.tipped_at
"""

DELETE_ODDS_OF_SNAPSHOTS = """
    DELETE FROM market.odds WHERE snapshot_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

DELETE_SNAPSHOTS = """
    DELETE FROM market.odds_snapshots WHERE snapshot_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

# Games with snapshots of a market set and no closing snapshot among them yet.
GAMES_WITH_NO_CLOSE = """
    SELECT DISTINCT game_id
    FROM (
        SELECT game_id
        FROM market.odds_snapshots
        GROUP BY game_id, market_set
        HAVING count(*) FILTER (WHERE snapshot_label = 'closing') = 0
    )
"""

# Games whose close is marked late and whose real tip, now known, came within the given seconds after
# that close was taken. The real tip arrives the morning after, with the play-by-play, and it can come
# before the books' start the close was judged by. No snapshot of the game is new by then, so
# nothing else brings its labels up again.
GAMES_WITH_LATE_CLOSE_TO_CHECK = f"""
    SELECT DISTINCT snapshot.game_id
    FROM market.odds_snapshots AS snapshot
    JOIN ({REAL_TIPS}) AS tip USING (game_id)
    WHERE snapshot.snapshot_label = 'closing'
      AND snapshot.is_late_close
      AND snapshot.snapshot_at >= tip.tipped_at - to_seconds(CAST(? AS DOUBLE))
"""

# The snapshots of the given games, with what their labels are worked out from.
SNAPSHOTS_TO_LABEL = """
    SELECT snapshot.snapshot_id, snapshot.game_id, snapshot.market_set, snapshot.slot_at,
           snapshot.snapshot_at, snapshot.starts_at, snapshot.is_historical, snapshot.snapshot_label,
           snapshot.is_late_close, game.game_date, game.tip_at
    FROM market.odds_snapshots AS snapshot
    JOIN core.games AS game USING (game_id)
    WHERE snapshot.game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))
    ORDER BY snapshot.snapshot_id
"""

SET_SNAPSHOT_LABELS = """
    UPDATE market.odds_snapshots AS snapshot
    SET snapshot_label = new.label, is_late_close = new.is_late
    FROM (
        SELECT unnest(CAST(? AS BIGINT[])) AS snapshot_id, unnest(CAST(? AS VARCHAR[])) AS label,
               unnest(CAST(? AS BOOLEAN[])) AS is_late
    ) AS new
    WHERE snapshot.snapshot_id = new.snapshot_id
"""

# What the player names builder reads: the players, the other names the seed file gives them, and who
# each team has listed in a season, in its box scores and its lineups.
PLAYER_FULL_NAMES = "SELECT player_id, full_name FROM ref.players"

OTHER_PLAYER_NAMES = "SELECT source, name, player_id FROM ref.player_names"

TEAM_LISTS = """
    SELECT DISTINCT game.season, listed.team_id, listed.player_id
    FROM (
        SELECT game_id, team_id, player_id FROM core.player_games
        UNION ALL
        SELECT game_id, team_id, player_id FROM pregame.lineups
    ) AS listed
    JOIN core.games AS game USING (game_id)
"""

# The players who came to each team in a season, before a game of it lists them: on a roster that was
# fetched live, or signed, traded for or claimed in the transaction log. A season starts on July 1.
TEAM_ARRIVALS = """
    SELECT DISTINCT year(day) - CAST(month(day) < 7 AS INTEGER) AS season, team_id, player_id
    FROM (
        SELECT CAST(known_at AT TIME ZONE 'America/New_York' AS DATE) AS day, team_id, player_id
        FROM ref.roster_pulls
        UNION ALL
        SELECT move_date, team_id, player_id
        FROM ref.transactions
        WHERE kind IN ('signing', 'trade', 'claim') AND withdrawn_at IS NULL
    ) AS arrived
"""


def _injury_names(which: str = "") -> str:
    return f"""
    SELECT game.season, report.team_id, report.player_name_raw, report.player_id, count(*)
    FROM pregame.injury_reports AS report
    JOIN core.games AS game USING (game_id)
    WHERE report.player_name_raw <> '' {which}
    GROUP BY ALL
    ORDER BY ALL
"""


# Every name on the injury reports, by the season and the team it is printed under and the player its
# rows have now, and the same for the reports' rows of the given games.
INJURY_NAMES = _injury_names()
INJURY_NAMES_OF_GAMES = _injury_names("AND report.game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))")


def _prop_names(which: str = "") -> str:
    return f"""
    SELECT snapshot.game_id, game.season, game.home_team_id, game.away_team_id, odds.player_name,
           odds.player_id, count(*)
    FROM market.odds AS odds
    JOIN market.odds_snapshots AS snapshot USING (snapshot_id)
    JOIN core.games AS game USING (game_id)
    WHERE odds.player_name IS NOT NULL AND snapshot.market_set = 'props' {which}
    GROUP BY ALL
    ORDER BY ALL
"""


# Every name in the prop odds, by the game it is priced in and the player its rows have now, and the same
# for the given games alone, whose snapshots lie in the given range.
PROP_NAMES = _prop_names()
PROP_NAMES_OF_GAMES = _prop_names(
    "AND odds.snapshot_id BETWEEN ? AND ? AND snapshot.game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))"
)

# The first and the last props snapshot of the given games. A snapshot's ID starts with its file's, so the
# prices of a few games lie close together, and the table's row groups outside the range are never read.
PROP_SNAPSHOT_RANGE = """
    SELECT min(snapshot_id), max(snapshot_id)
    FROM market.odds_snapshots
    WHERE market_set = 'props' AND game_id IN (SELECT unnest(CAST(? AS VARCHAR[])))
"""

# Write the player a name was matched to, on the rows that still have the one they were read with. A name
# that was matched to nobody loses the player it had.
SET_INJURY_PLAYERS = """
    UPDATE pregame.injury_reports AS report
    SET player_id = found.player_id
    FROM (
        SELECT unnest(CAST(? AS INTEGER[])) AS season, unnest(CAST(? AS INTEGER[])) AS team_id,
               unnest(CAST(? AS VARCHAR[])) AS name, unnest(CAST(? AS INTEGER[])) AS was,
               unnest(CAST(? AS INTEGER[])) AS player_id
    ) AS found, core.games AS game
    WHERE report.game_id = game.game_id
      AND game.season = found.season
      AND report.team_id = found.team_id
      AND report.player_name_raw = found.name
      AND report.player_id IS NOT DISTINCT FROM found.was
"""

SET_ODDS_PLAYERS = """
    UPDATE market.odds AS odds
    SET player_id = found.player_id
    FROM (
        SELECT unnest(CAST(? AS VARCHAR[])) AS game_id, unnest(CAST(? AS VARCHAR[])) AS name,
               unnest(CAST(? AS INTEGER[])) AS was, unnest(CAST(? AS INTEGER[])) AS player_id
    ) AS found, market.odds_snapshots AS snapshot
    WHERE odds.snapshot_id BETWEEN ? AND ?
      AND odds.snapshot_id = snapshot.snapshot_id
      AND snapshot.market_set = 'props'
      AND snapshot.game_id = found.game_id
      AND odds.player_name = found.name
      AND odds.player_id IS NOT DISTINCT FROM found.was
"""

# The names of one source, each with the player it means, the nearest player and how it was matched.
ID_MAP = """
    SELECT source_id, nba_id, suggested_nba_id, match_method
    FROM ref.id_map
    WHERE entity_type = ? AND source = ?
"""

DELETE_ID_MAP = """
    DELETE FROM ref.id_map
    WHERE entity_type = ? AND source = ? AND source_id IN (SELECT unnest(CAST(? AS VARCHAR[])))
"""

INSERT_ID_MAP = _insert_lists(
    "ref.id_map",
    (
        "entity_type VARCHAR",
        "source VARCHAR",
        "source_id VARCHAR",
        "nba_id VARCHAR",
        "suggested_nba_id VARCHAR",
        "match_method VARCHAR",
        "is_verified BOOLEAN",
    ),
)

# The names matched to a player, the shared names and the names waiting for review, by source.
ID_MAP_COUNTS = """
    SELECT source, count(nba_id), count(*) FILTER (WHERE match_method = 'shared'),
           count(*) FILTER (WHERE match_method IS NULL)
    FROM ref.id_map
    WHERE entity_type = 'player'
    GROUP BY source
    ORDER BY source
"""

# Snapshots, prices and games by market set and season, and the games with a closing snapshot.
ODDS_COUNTS = """
    SELECT game.season, snapshot.market_set, count(*), sum(snapshot.prices),
           count(DISTINCT snapshot.game_id),
           count(DISTINCT snapshot.game_id) FILTER (WHERE snapshot.snapshot_label = 'closing'),
           count(DISTINCT snapshot.game_id) FILTER (WHERE snapshot.is_late_close)
    FROM market.odds_snapshots AS snapshot
    JOIN core.games AS game USING (game_id)
    GROUP BY game.season, snapshot.market_set
    ORDER BY game.season, snapshot.market_set
"""

# The injury reports.

# Every game the schedule has, to find the game a report means by its date and its two teams.
GAMES_BY_DAY = "SELECT game_date, away_team_id, home_team_id, game_id FROM core.games"

REASON_KEYWORDS = "SELECT keyword, reason_category FROM ref.reason_keywords ORDER BY sort_order, keyword"

# The file each loaded report's rows came from.
INJURY_REPORT_FILES = "SELECT report_at, max(source_file_id) FROM pregame.injury_reports GROUP BY report_at"

# The file each of some report times is loaded from, with when it was fetched.
INJURY_REPORTS_HELD = """
    SELECT held.report_at, held.file_id, file.fetched_at
    FROM (SELECT report_at, max(source_file_id) AS file_id FROM pregame.injury_reports
          WHERE report_at IN (SELECT unnest(CAST(? AS TIMESTAMPTZ[]))) GROUP BY report_at) AS held
    JOIN ops.source_files AS file USING (file_id)
"""

DELETE_INJURY_REPORTS = """
    DELETE FROM pregame.injury_reports
    WHERE report_at IN (SELECT unnest(CAST(? AS TIMESTAMPTZ[])))
"""

INSERT_INJURY_REPORTS = _insert_lists(
    "pregame.injury_reports",
    (
        "report_at TIMESTAMPTZ",
        "game_id VARCHAR",
        "team_id INTEGER",
        "player_id INTEGER",
        "player_name_raw VARCHAR",
        "status VARCHAR",
        "reason VARCHAR",
        "reason_category VARCHAR",
        *_STANDARD,
    ),
)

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

LOAD_COUNTS = """
    SELECT game.season,
           count(*) FILTER (WHERE game.load_status <> 'none'),
           count(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM core.player_spells AS spell WHERE spell.game_id = game.game_id
           )),
           count(*) FILTER (WHERE game.status = 'final' AND game.season_type <> 'preseason'),
           count(*) FILTER (WHERE game.load_status = 'full')
    FROM core.games AS game
    GROUP BY game.season
    ORDER BY game.season
"""

INJURY_REPORT_COUNTS = """
    SELECT game.season, count(DISTINCT report.report_at), count(*),
           count(*) FILTER (WHERE report.status = 'not_submitted'),
           count(*) FILTER (
               WHERE report.reason_category IS NULL AND regexp_matches(report.reason, '[A-Za-z]')
           )
    FROM pregame.injury_reports AS report
    JOIN core.games AS game USING (game_id)
    GROUP BY game.season
    ORDER BY game.season
"""

# The held list: every game whose newest load stopped at a step, with the step and the reason.
HELD_GAMES = """
    SELECT game.game_id, game.game_date,
           coalesce(away.abbreviation, game.away_team_id::VARCHAR),
           coalesce(home.abbreviation, game.home_team_id::VARCHAR),
           game.load_status, load.held_at_step, load.message
    FROM ops.game_loads AS load
    JOIN core.games AS game USING (game_id)
    LEFT JOIN ref.teams AS home ON home.team_id = game.home_team_id
    LEFT JOIN ref.teams AS away ON away.team_id = game.away_team_id
    WHERE load.held_at_step IS NOT NULL
      AND load.load_id = (SELECT max(load_id) FROM ops.game_loads AS other WHERE other.game_id = load.game_id)
    ORDER BY game.game_date, game.game_id
"""

# Final games that no load has tried, leaving the preseason out.
NEVER_TRIED = """
    SELECT count(*)
    FROM core.games AS game
    WHERE game.status = 'final' AND game.season_type <> 'preseason'
      AND NOT EXISTS (SELECT 1 FROM ops.game_loads AS load WHERE load.game_id = game.game_id)
"""

# The newest attempt at each game that didn't get its box score loaded.
FAILED_LOADS = """
    SELECT game_id, held_at_step, message
    FROM ops.game_loads AS load
    WHERE status = 'failed'
      AND load_id = (SELECT max(load_id) FROM ops.game_loads AS other WHERE other.game_id = load.game_id)
    ORDER BY game_id
"""

# The transaction log.

_TRANSACTION_COLUMNS = (
    "log_group VARCHAR",
    "team_id INTEGER",
    "player_id INTEGER",
    "move_date DATE",
    "kind VARCHAR",
    "from_team_id INTEGER",
    "contract_type VARCHAR",
    "description VARCHAR",
    "known_at TIMESTAMPTZ",
    "is_backfill BOOLEAN",
    "withdrawn_at TIMESTAMPTZ",
    "source VARCHAR",
    "source_file_id BIGINT",
    "parser_version INTEGER",
)

# Every stored move, in the columns above.
TRANSACTIONS = f"""
    SELECT {", ".join(column.split()[0] for column in _TRANSACTION_COLUMNS)}
    FROM ref.transactions
"""

DELETE_TRANSACTIONS = "DELETE FROM ref.transactions"

# Write moves, new or changed. Each value is a list with one entry a move, and the last is the times
# the rows are written.
UPSERT_TRANSACTIONS = (
    _insert_lists("ref.transactions", (*_TRANSACTION_COLUMNS, "loaded_at TIMESTAMPTZ"))
    + """
    ON CONFLICT (log_group, team_id, player_id) DO UPDATE SET
        move_date = excluded.move_date, kind = excluded.kind, from_team_id = excluded.from_team_id,
        contract_type = excluded.contract_type, description = excluded.description,
        known_at = excluded.known_at, is_backfill = excluded.is_backfill,
        withdrawn_at = excluded.withdrawn_at, source = excluded.source,
        source_file_id = excluded.source_file_id, parser_version = excluded.parser_version,
        loaded_at = excluded.loaded_at
"""
)

# The roster pulls.

DELETE_ROSTER_PULLS = """
    DELETE FROM ref.roster_pulls WHERE source_file_id IN (SELECT unnest(CAST(? AS BIGINT[])))
"""

INSERT_ROSTER_PULLS = _insert_lists(
    "ref.roster_pulls",
    (
        "team_id INTEGER",
        "known_at TIMESTAMPTZ",
        "player_id INTEGER",
        "source VARCHAR",
        "source_file_id BIGINT",
        "parser_version INTEGER",
        "loaded_at TIMESTAMPTZ",
    ),
)

# The rosters builder: the four records of who was on a team.

# The log's moves that it still shows.
ROSTER_MOVES = """
    SELECT log_group, team_id, player_id, move_date, kind, from_team_id, contract_type, known_at
    FROM ref.transactions
    WHERE withdrawn_at IS NULL
"""

# Each team's list in each loaded game: everyone the box score names for it, whether or not he
# played.
BOX_SCORE_LISTS = """
    SELECT game.season, game.game_date, game.tip_at, listed.team_id,
           list(listed.player_id ORDER BY listed.player_id)
    FROM core.player_games AS listed
    JOIN core.games AS game USING (game_id)
    GROUP BY game.game_id, game.season, game.game_date, game.tip_at, listed.team_id
"""

ROSTER_PULL_LISTS = """
    SELECT team_id, known_at, list(player_id ORDER BY player_id)
    FROM ref.roster_pulls
    GROUP BY team_id, known_at
"""

# Each team's newest roster that was fetched live, with the coach whose spell has no end. The roster
# is a file below the data folder.
HEAD_COACHES_TO_CHECK = """
    SELECT team.abbreviation, file.path, spell.coach
    FROM (SELECT team_id, arg_max(source_file_id, known_at) AS file_id
          FROM ref.roster_pulls GROUP BY team_id) AS pull
    JOIN ops.source_files AS file USING (file_id)
    JOIN ref.teams AS team USING (team_id)
    LEFT JOIN ref.coach_spells AS spell ON spell.team_id = pull.team_id AND spell.to_date IS NULL
    ORDER BY team.abbreviation
"""

# The first injury report of each Eastern day that names a player under a team.
INJURY_REPORT_SIGHTINGS = """
    SELECT team_id, player_id, min(report_at)
    FROM pregame.injury_reports
    WHERE player_id IS NOT NULL
    GROUP BY team_id, player_id, CAST(report_at AT TIME ZONE 'America/New_York' AS DATE)
"""

_ROSTER_COLUMNS = (
    "player_id INTEGER",
    "team_id INTEGER",
    "start_date DATE",
    "end_date DATE",
    "joined_date DATE",
    "contract_type VARCHAR",
    "known_at TIMESTAMPTZ",
    "known_from VARCHAR",
    "end_known_at TIMESTAMPTZ",
    "end_known_from VARCHAR",
)

# Every stored spell, in the columns above.
ROSTERS = f"""
    SELECT {", ".join(column.split()[0] for column in _ROSTER_COLUMNS)}
    FROM ref.rosters
"""

# Remove the spells with these keys. Each value is a list with one entry a spell.
DELETE_ROSTER_SPELLS = """
    DELETE FROM ref.rosters
    WHERE (player_id, team_id, start_date) IN (
        SELECT (unnest(CAST(? AS INTEGER[])), unnest(CAST(? AS INTEGER[])), unnest(CAST(? AS DATE[])))
    )
"""

# Write spells, new or changed. The last value is the times the rows are written.
UPSERT_ROSTERS = (
    _insert_lists("ref.rosters", (*_ROSTER_COLUMNS, "loaded_at TIMESTAMPTZ"))
    + """
    ON CONFLICT (player_id, team_id, start_date) DO UPDATE SET
        end_date = excluded.end_date, joined_date = excluded.joined_date,
        contract_type = excluded.contract_type, known_at = excluded.known_at,
        known_from = excluded.known_from, end_known_at = excluded.end_known_at,
        end_known_from = excluded.end_known_from, loaded_at = excluded.loaded_at
"""
)

# The builder's check, by season: each team's list in each regular season game, set against the
# roster known at an hour of that morning, Eastern. The value is the hour. It gives the team-games,
# those whose list has a player the morning roster lacks, those where such a player played 10 minutes
# or more, those whose morning roster has a player the list lacks, and the players behind the counts.
MORNING_ROSTER_CHECK = """
    WITH listed AS (
        SELECT game.season, game.game_id, row.team_id, row.player_id,
               timezone('America/New_York', CAST(game.game_date AS TIMESTAMP) + to_hours(CAST(? AS INTEGER)))
                   AS cutoff,
               coalesce(row.seconds, 0) >= 600 AS is_regular
        FROM core.player_games AS row
        JOIN core.games AS game USING (game_id)
        WHERE game.season_type = 'regular'
    ),
    team_games AS (
        SELECT DISTINCT season, game_id, team_id, cutoff FROM listed
    ),
    known AS (
        SELECT played.game_id, played.team_id, spell.player_id
        FROM team_games AS played
        JOIN ref.rosters AS spell
          ON spell.team_id = played.team_id
         AND spell.known_at <= played.cutoff
         AND (spell.end_known_at IS NULL OR spell.end_known_at > played.cutoff)
    ),
    compared AS (
        SELECT coalesce(listed.game_id, known.game_id) AS game_id,
               coalesce(listed.team_id, known.team_id) AS team_id,
               count(*) FILTER (WHERE known.player_id IS NULL) AS lacking,
               count(*) FILTER (WHERE known.player_id IS NULL AND listed.is_regular) AS regulars,
               count(*) FILTER (WHERE listed.player_id IS NULL) AS extra
        FROM listed
        FULL JOIN known
          ON known.game_id = listed.game_id AND known.team_id = listed.team_id
         AND known.player_id = listed.player_id
        GROUP BY ALL
    )
    SELECT played.season, count(*),
           count(*) FILTER (WHERE compared.lacking > 0),
           count(*) FILTER (WHERE compared.regulars > 0),
           count(*) FILTER (WHERE compared.extra > 0),
           CAST(sum(compared.lacking) AS BIGINT), CAST(sum(compared.extra) AS BIGINT)
    FROM team_games AS played
    JOIN compared USING (game_id, team_id)
    GROUP BY played.season
    ORDER BY played.season
"""

# Each time a player who went on to play 10 minutes or more of a regular season game wasn't on his
# team's roster as it was known that morning, oldest first, with his name and his team's.
MORNING_ROSTER_MISSES = """
    WITH played AS (
        SELECT game.season, game.game_id, game.game_date, row.team_id, row.player_id,
               timezone('America/New_York', CAST(game.game_date AS TIMESTAMP) + to_hours(CAST(? AS INTEGER)))
                   AS cutoff
        FROM core.player_games AS row
        JOIN core.games AS game USING (game_id)
        WHERE game.season_type = 'regular' AND coalesce(row.seconds, 0) >= 600
    )
    SELECT played.season, played.game_id, played.game_date, played.team_id, played.player_id,
           played.cutoff, team.abbreviation, player.full_name
    FROM played
    LEFT JOIN ref.teams AS team ON team.team_id = played.team_id
    LEFT JOIN ref.players AS player ON player.player_id = played.player_id
    WHERE NOT EXISTS (
        SELECT 1
        FROM ref.rosters AS spell
        WHERE spell.team_id = played.team_id
          AND spell.player_id = played.player_id
          AND spell.known_at <= played.cutoff
          AND (spell.end_known_at IS NULL OR spell.end_known_at > played.cutoff)
    )
    ORDER BY played.game_date, played.game_id, played.team_id, played.player_id
"""

# What the status command shows of the log and the rosters.
TRANSACTION_COUNTS = "SELECT count(*), count(withdrawn_at) FROM ref.transactions"
ROSTER_COUNTS = "SELECT count(*), count(*) FILTER (WHERE end_known_at IS NULL) FROM ref.rosters"
