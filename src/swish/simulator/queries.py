"""Every SQL statement of the simulator.

The loop itself reads no table. These are for the two things around it that do: the files a run is
kept in, and step S2's check, which counts the league's rates from a season's chances, reads the
stints of its games to replay their rotations, and reads their box scores to set the simulated
games against.

A statement returns whole counts in a stated order, and the Python that reads it does the
arithmetic, as in ``swish.features``.
"""

SET_UTC = "SET TimeZone = 'UTC'"

# A run's files. Each statement reads the arrays its caller holds under the name ``rows``.


def _file(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


def write_rows(file: str) -> str:
    return f"COPY (SELECT * FROM rows) TO {_file(file)} (FORMAT PARQUET, COMPRESSION ZSTD)"


READ_PLAYER_LINES = "SELECT * FROM read_parquet(?) ORDER BY sim, team, place"
READ_TEAM_LINES = "SELECT * FROM read_parquet(?) ORDER BY sim, team"
READ_ON_FLOOR = "SELECT * FROM read_parquet(?) ORDER BY team, place, step"

# Step S2's check. Each statement's parameters are a season and a season type, and each reads the
# games of them that are final and have their play-by-play loaded.

_GAMES = """
    SELECT game_id, game_date, home_team_id, away_team_id, coalesce(periods, 4) AS periods
    FROM core.games
    WHERE season = ? AND season_type = ? AND status = 'final' AND load_status = 'full'
"""

GAMES = f"{_GAMES} ORDER BY game_date, game_id"

# Every chance of those games, counted by everything the rates are made from. A chance is kept by
# the offense when its possession has another chance after it. Regulation is the first 2,880
# seconds from the tip.
CHANCES = f"""
    WITH games AS ({_GAMES}), described AS (
        SELECT
            chances.end_type,
            chances.player_id IS NOT NULL AS has_player,
            chances.zone,
            chances.shot_value,
            coalesce(chances.is_made, false) AS is_made,
            chances.is_shooting_foul,
            chances.turnover_type,
            chances.assist_player_id IS NOT NULL AS is_assisted,
            chances.block_player_id IS NOT NULL AS is_blocked,
            chances.rebound_type,
            later.chance_id IS NOT NULL AS is_kept,
            chances.fta,
            chances.ftm,
            len(chances.other_foul_actions) AS other_fouls,
            chances.start_seconds < 2880 AS is_regulation,
            chances.is_heave
        FROM core.chances AS chances
        JOIN games ON games.game_id = chances.game_id
        LEFT JOIN core.chances AS later
            ON later.possession_id = chances.possession_id AND later.seq = chances.seq + 1
    )
    SELECT
        end_type, has_player, zone, shot_value, is_made, is_shooting_foul, turnover_type, is_assisted,
        is_blocked, rebound_type, is_kept, fta, ftm, other_fouls, is_regulation, is_heave,
        count(*) AS chances
    FROM described
    GROUP BY ALL
    ORDER BY ALL
"""

# How long the chances took, in whole tenths of a second, without the ones the horn ended.
CHANCE_LENGTHS = f"""
    WITH games AS ({_GAMES})
    SELECT
        CAST(round(greatest(chances.end_seconds - chances.start_seconds, 0) * 10) AS INTEGER) AS tenths,
        count(*) AS chances
    FROM core.chances AS chances
    JOIN games ON games.game_id = chances.game_id
    WHERE chances.end_type <> 'period_end'
    GROUP BY tenths
    ORDER BY tenths
"""

# The same by how each chance started.
CHANCE_LENGTHS_BY_START = f"""
    WITH games AS ({_GAMES})
    SELECT
        chances.start_type,
        CAST(round(greatest(chances.end_seconds - chances.start_seconds, 0) * 10) AS INTEGER) AS tenths,
        count(*) AS chances
    FROM core.chances AS chances
    JOIN games ON games.game_id = chances.game_id
    WHERE chances.end_type <> 'period_end'
    GROUP BY chances.start_type, tenths
    ORDER BY chances.start_type, tenths
"""

# The same of the chances that began with some seconds or more left in their period. The parameters
# are the season, the season type and the seconds.
EARLY_LENGTHS_BY_START = f"""
    WITH games AS ({_GAMES}), timed AS (
        SELECT
            chances.start_type, chances.start_seconds, chances.end_seconds,
            CASE WHEN chances.start_seconds < 2880
                THEN 720 - chances.start_seconds % 720
                ELSE 300 - (chances.start_seconds - 2880) % 300 END AS left_at_start
        FROM core.chances AS chances
        JOIN games ON games.game_id = chances.game_id
        WHERE chances.end_type <> 'period_end'
    )
    SELECT
        start_type, CAST(round(greatest(end_seconds - start_seconds, 0) * 10) AS INTEGER) AS tenths,
        count(*) AS chances
    FROM timed
    WHERE left_at_start >= ?
    GROUP BY start_type, tenths
    ORDER BY start_type, tenths
"""

# Each team's box score line in each of those games, with whether it was at home and how many periods
# the game went to.
TEAM_LINES = f"""
    WITH games AS ({_GAMES})
    SELECT
        lines.game_id, lines.team_id, lines.team_id = games.home_team_id AS is_home, games.periods,
        lines.points, lines.possessions, lines.fgm,
        lines.fga, lines.fg3m, lines.fg3a, lines.ftm, lines.fta, lines.oreb, lines.dreb, lines.ast,
        lines.stl, lines.blk, lines.tov, lines.pf
    FROM core.team_games AS lines
    JOIN games ON games.game_id = lines.game_id
    ORDER BY lines.game_id, lines.team_id
"""

# The stints of those games, in each game's order.
STINTS = f"""
    WITH games AS ({_GAMES})
    SELECT
        stints.game_id, stints.start_seconds, stints.end_seconds, stints.home_player_ids,
        stints.away_player_ids
    FROM core.stints AS stints
    JOIN games ON games.game_id = stints.game_id
    ORDER BY stints.game_id, stints.seq
"""

# The seconds each player played in those games, for the ones who played.
PLAYER_SECONDS = f"""
    WITH games AS ({_GAMES})
    SELECT lines.game_id, lines.player_id, lines.seconds
    FROM core.player_games AS lines
    JOIN games ON games.game_id = lines.game_id
    WHERE lines.seconds > 0
    ORDER BY lines.game_id, lines.player_id
"""
