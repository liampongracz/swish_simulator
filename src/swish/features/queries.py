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
SET_DRAFTS = "SET VARIABLE known_drafts = CAST(? AS BIGINT[])"
CLEAR_DRAFTS = "RESET VARIABLE known_drafts"
CLEAR_RESULTS_THROUGH = "RESET VARIABLE known_results_through"
OPEN_CUTOFF = "SELECT getvariable('known_cutoff')"


# DuckDB 2.0 turns a list of five or more constants after IN that it can't push into a table's scan
# into a join against the list, and in some plans it then loses that join and stops with "Failed to
# bind column reference "IN (...)"". A list that may end up above a join is spelled out instead, one
# comparison for each code, which DuckDB leaves alone and still pushes into a scan where it can.
def one_of(column: str, codes: Sequence[str]) -> str:
    """``column IN (codes)``, spelled out."""
    return "(" + " OR ".join(f"{column} = '{code}'" for code in codes) + ")"


def none_of(column: str, codes: Sequence[str]) -> str:
    """``column NOT IN (codes)``, spelled out."""
    return "(" + " AND ".join(f"{column} <> '{code}'" for code in codes) + ")"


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

# The miles of the earth's radius, as ``swish.parsers.builders.schedule_context`` has them.
_EARTH_MILES = 3958.8

_TEAM_SCHEDULE = KnownView(
    "known_team_schedule",
    "One row per team per game on the schedule, with how rested the team is and how far it has come, "
    "worked out here from the games before it that weren't known to be postponed.",
    # The rest and the travel are worked out from the team's game before, in the same season, as
    # swish.parsers.builders.schedule_context works out the columns of core.team_games: the days
    # between the two dates, whether that is 1, the miles between the two arenas to a tenth, and the
    # hours between their clocks at this game's tip, or at noon Eastern while it has no tip. The game
    # before is the team's last one of any kind that wasn't postponed. Those stored columns aren't
    # read here, because the parser skips every game that has been postponed since, and a reader
    # mustn't know of a postponement until the game's day has passed.
    f"""
    CREATE OR REPLACE TEMP VIEW known_team_schedule AS
    WITH sides AS (
        SELECT
            game_id, season, season_type, game_date, tip_at, home_team_id AS team_id,
            away_team_id AS opponent_team_id, TRUE AS is_home, venue_id, venue_latitude,
            venue_longitude, venue_timezone, is_postponed
        FROM known_schedule
        UNION ALL
        SELECT
            game_id, season, season_type, game_date, tip_at, away_team_id AS team_id,
            home_team_id AS opponent_team_id, FALSE AS is_home, venue_id, venue_latitude,
            venue_longitude, venue_timezone, is_postponed
        FROM known_schedule
    ),
    placed AS (
        SELECT
            *,
            coalesce(tip_at, timezone('America/New_York', CAST(game_date AS TIMESTAMP) + INTERVAL 12 HOUR))
                AS moment
        FROM sides
    ),
    after AS (
        SELECT
            *,
            last_value(
                CASE WHEN NOT is_postponed THEN {{
                    'game_date': game_date,
                    'latitude': venue_latitude,
                    'longitude': venue_longitude,
                    'timezone': venue_timezone
                }} END
                IGNORE NULLS
            ) OVER (
                PARTITION BY team_id, season
                ORDER BY game_date, moment, game_id
                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
            ) AS before
        FROM placed
    ),
    apart AS (
        SELECT
            *,
            sqrt(
                pow(sin((radians(venue_latitude) - radians(before.latitude)) / 2), 2)
                + cos(radians(before.latitude)) * cos(radians(venue_latitude))
                    * pow(sin(radians(venue_longitude - before.longitude) / 2), 2)
            ) AS half_chord
        FROM after
    )
    SELECT
        game_id, season, season_type, game_date, tip_at, team_id, opponent_team_id, is_home, venue_id,
        CAST(game_date - before.game_date AS INTEGER) AS rest_days,
        game_date - before.game_date = 1 AS is_back_to_back,
        round(2 * {_EARTH_MILES} * asin(CASE WHEN half_chord > 1.0 THEN 1.0 ELSE half_chord END), 1)
            AS travel_miles,
        CAST(round(
            date_diff(
                'second', timezone(before.timezone, moment), timezone(venue_timezone, moment)
            ) / 3600.0
        ) AS INTEGER) AS tz_shift_hours,
        is_postponed
    FROM apart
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

_PLAYER_STATS = KnownView(
    "known_player_stats",
    "What the tracking and hustle box scores measured of each player in each game in known_games: one "
    "row for each statistic, such as touches or passes, for a player who played. A statistic that "
    "wasn't measured has no row.",
    """
    CREATE OR REPLACE TEMP VIEW known_player_stats AS
    SELECT
        stats.game_id, games.season, games.season_type, games.game_date, stats.player_id,
        stats.stat_group, stats.stat_name, stats.value
    FROM core.player_game_stats AS stats
    JOIN known_games AS games ON games.game_id = stats.game_id
    """,
)

_STINTS = KnownView(
    "known_stints",
    "Each stretch of a game in known_games with the same ten players on the floor: the two fives, and "
    "the possessions and points of each team in it. Only for a game whose play-by-play is loaded.",
    """
    CREATE OR REPLACE TEMP VIEW known_stints AS
    SELECT
        stints.game_id, games.season, games.season_type, games.game_date, stints.seq,
        stints.start_seconds, stints.end_seconds, stints.start_margin, stints.home_player_ids,
        stints.away_player_ids, stints.home_possessions, stints.away_possessions, stints.home_points,
        stints.away_points
    FROM core.stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    """,
)

_CHANCES = KnownView(
    "known_chances",
    "Each chance of a game in known_games: its place in its possession, how it began and how it "
    "ended, who ended it and from where, and the five on offense and the five on defense at the "
    "action that ended it, with its period, whether the defense was in the penalty as its "
    "possession began and the fouls not on a shot during it. Only for a game whose play-by-play is "
    "loaded.",
    # The stint is the one on the floor at the action that ended the chance: the foul, for free
    # throws. The possession gives the team with the ball, and when it began and how far apart the
    # teams were then, which is what the garbage-time rule reads, its period, and whether the
    # defense was in the penalty as it began (H3).
    """
    CREATE OR REPLACE TEMP VIEW known_chances AS
    SELECT
        chances.chance_id, chances.game_id, games.season, games.season_type, games.game_date,
        chances.seq, possessions.offense_team_id, possessions.defense_team_id,
        possessions.offense_team_id = games.home_team_id AS is_home_offense,
        CASE WHEN possessions.offense_team_id = games.home_team_id
            THEN stints.home_player_ids ELSE stints.away_player_ids END AS offense_player_ids,
        CASE WHEN possessions.offense_team_id = games.home_team_id
            THEN stints.away_player_ids ELSE stints.home_player_ids END AS defense_player_ids,
        possessions.start_seconds AS possession_start_seconds, possessions.start_margin,
        chances.start_seconds, chances.end_seconds, chances.start_type, chances.end_type,
        chances.player_id, chances.zone, chances.shot_value, chances.is_made, chances.is_shooting_foul,
        chances.turnover_type, chances.assist_player_id, chances.block_player_id,
        chances.steal_player_id, chances.foul_player_id, chances.fta, chances.ftm,
        chances.rebound_type, chances.rebound_player_id, chances.is_heave, possessions.period,
        possessions.is_defense_in_bonus, chances.other_foul_actions
    FROM core.chances AS chances
    JOIN core.possessions AS possessions ON possessions.possession_id = chances.possession_id
    JOIN core.stints AS stints ON stints.stint_id = chances.stint_id
    JOIN known_games AS games ON games.game_id = chances.game_id
    """,
)

# The fouls the box score counts as a player's personal fouls, six of which put him out: every kind
# the feed calls personal or offensive, as in ref.codes and in swish.parsers.sources.events. A
# technical foul is none of them.
PERSONAL_FOULS = (
    "personal",
    "shooting",
    "loose_ball",
    "take",
    "transition_take",
    "away_from_play",
    "clear_path",
    "flagrant_1",
    "flagrant_2",
    "double_personal",
    "offensive",
    "charge",
    "offensive_off_the_ball",
)

_FOULS = KnownView(
    "known_fouls",
    "Each personal foul of a game in known_games, offensive fouls included: who was charged, for "
    "which team, in which period and how long after the tip, who drew it and which official called "
    "it, where the feed says, and the team with the ball and the two fives on the floor, where the "
    "action is in a possession. Only for a game whose play-by-play is loaded.",
    f"""
    CREATE OR REPLACE TEMP VIEW known_fouls AS
    SELECT
        events.game_id, games.season, games.season_type, games.game_date, events.order_number,
        events.action_number, events.period, events.elapsed_seconds, events.team_id, events.player_id,
        events.sub_type, events.foul_drawn_player_id AS drawn_player_id, events.official_id,
        possessions.offense_team_id, possessions.start_margin,
        possessions.start_seconds AS possession_start_seconds,
        CASE WHEN possessions.offense_team_id = games.home_team_id THEN stints.home_player_ids
            WHEN possessions.offense_team_id = games.away_team_id THEN stints.away_player_ids
            END AS offense_player_ids,
        CASE WHEN possessions.offense_team_id = games.home_team_id THEN stints.away_player_ids
            WHEN possessions.offense_team_id = games.away_team_id THEN stints.home_player_ids
            END AS defense_player_ids
    FROM core.events AS events
    JOIN known_games AS games ON games.game_id = events.game_id
    LEFT JOIN core.possessions AS possessions ON possessions.possession_id = events.possession_id
    LEFT JOIN core.stints AS stints ON stints.stint_id = events.stint_id
    WHERE events.action_type = 'foul'
        AND {one_of("events.sub_type", PERSONAL_FOULS)}
        AND events.player_id IS NOT NULL
        AND events.team_id IS NOT NULL
    """,
)

_MATCHUPS = KnownView(
    "known_matchups",
    "The matchup box score of each game in known_games: for each player on offense and each "
    "defender who guarded him, how long and for how many possessions, and what the player on "
    "offense did against him. A box score marked hollow or partial has its numbers missing.",
    """
    CREATE OR REPLACE TEMP VIEW known_matchups AS
    SELECT
        matchups.game_id, games.season, games.season_type, games.game_date, matchups.off_player_id,
        matchups.def_player_id, matchups.matchup_seconds, matchups.partial_possessions,
        matchups.points, matchups.fgm, matchups.fga, matchups.fg3m, matchups.fg3a, matchups.ast,
        matchups.tov
    FROM core.player_matchups AS matchups
    JOIN known_games AS games ON games.game_id = matchups.game_id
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

_REFEREES = KnownView(
    "known_referees",
    "Every row of every version of the referee assignments known at or before the cutoff: one for "
    "each official of a game, with his role where the page gave one. A game no saved page lists has its "
    "crew from the box score, known from 9:00 AM Eastern on its day. An official named before his "
    "first game here has the ID that game gave him: the page had his name, and the ID only says who "
    "he is.",
    """
    CREATE OR REPLACE TEMP VIEW known_referees AS
    SELECT game_id, official_id, role, known_at, is_backfill
    FROM pregame.referee_assignments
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

_OVERRIDES = KnownView(
    "known_overrides",
    "Every saved manual override in force at the cutoff: entered at or before it, and not withdrawn or "
    "expired by then. No draft.",
    """
    CREATE OR REPLACE TEMP VIEW known_overrides AS
    SELECT
        override_id, game_id, team_id, player_id, override_type, value, value_text, entered_at,
        expires_at
    FROM model.overrides
    WHERE NOT is_draft
      AND entered_at <= getvariable('known_cutoff')
      AND (withdrawn_at IS NULL OR withdrawn_at > getvariable('known_cutoff'))
      AND expires_at > getvariable('known_cutoff')
    """,
)

# The same for a what-if run, with the draft overrides it was asked for beside the saved ones. A draft is
# entered after the cutoff of the run it is tried on, and names its game, so it stands over a saved one of
# the same type. Only a reader opened with drafts makes this view, and the next reader on the connection
# makes the plain one again.
DRAFTED_OVERRIDES = f"""
    {_OVERRIDES.sql.rstrip()}
    UNION ALL
    SELECT
        override_id, game_id, team_id, player_id, override_type, value, value_text, entered_at,
        expires_at
    FROM model.overrides
    WHERE is_draft AND is_active
      AND list_contains(getvariable('known_drafts'), override_id)
      AND getvariable('known_cutoff') IS NOT NULL
"""

_PLAYERS = KnownView(
    "known_players",
    "What is on file of each player that no game changes: his birth date, his height, weight and "
    "wingspan, his listed position, and the year, round and overall pick of his draft. An undrafted "
    "player has no draft. His first season isn't here, as it isn't known until he has played.",
    """
    CREATE OR REPLACE TEMP VIEW known_players AS
    SELECT
        player_id, birth_date, height_in, weight_lb, wingspan_in, position, draft_year, draft_round,
        draft_pick
    FROM ref.players
    """,
)

_PLAYER_SEASONS = KnownView(
    "known_player_seasons",
    "Each player's regular season totals for each season that was over by the cutoff: his age, games "
    "and minutes, and his points, rebounds, assists, made threes, steals, blocks and turnovers. A "
    "season is over from 1 July of its second year, the day the reference loader takes, and not "
    "while a regular season game of it is still to be played.",
    """
    CREATE OR REPLACE TEMP VIEW known_player_seasons AS
    SELECT
        player_id, season, age, games, minutes,
        CAST(totals ->> 'pts' AS DOUBLE) AS points,
        CAST(totals ->> 'oreb' AS DOUBLE) + CAST(totals ->> 'dreb' AS DOUBLE) AS rebounds,
        CAST(totals ->> 'ast' AS DOUBLE) AS assists,
        CAST(totals ->> 'fg3m' AS DOUBLE) AS threes,
        CAST(totals ->> 'stl' AS DOUBLE) AS steals,
        CAST(totals ->> 'blk' AS DOUBLE) AS blocks,
        CAST(totals ->> 'tov' AS DOUBLE) AS turnovers
    FROM ref.player_seasons AS totals
    WHERE make_date(season + 1, 7, 1) <= getvariable('known_results_through')
        AND NOT EXISTS (
            SELECT 1
            FROM core.games AS game
            WHERE game.season = totals.season
                AND game.season_type = 'regular'
                AND game.game_date > getvariable('known_results_through')
        )
    """,
)

_TEAMS = KnownView(
    "known_teams",
    "Each team's conference and division, which no game changes.",
    """
    CREATE OR REPLACE TEMP VIEW known_teams AS
    SELECT team_id, conference, division
    FROM ref.teams
    """,
)

_COACHES = KnownView(
    "known_coaches",
    "Who has coached each team, from the hand-kept list: each spell that had begun by the cutoff's "
    "Eastern date, and the day it ended where that day had passed. A spell still running at the "
    "cutoff has no end, whatever came after.",
    """
    CREATE OR REPLACE TEMP VIEW known_coaches AS
    SELECT
        team_id, coach, from_date,
        CASE
            WHEN to_date < CAST(timezone('America/New_York', getvariable('known_cutoff')) AS DATE)
            THEN to_date
        END AS to_date
    FROM ref.coach_spells
    WHERE from_date <= CAST(timezone('America/New_York', getvariable('known_cutoff')) AS DATE)
    """,
)

# In the order they are made: a view that reads another comes after it.
KNOWN_VIEWS: tuple[KnownView, ...] = (
    _SCHEDULE,
    _TEAM_SCHEDULE,
    _GAMES,
    _TEAM_GAMES,
    _PLAYER_GAMES,
    _PLAYER_STATS,
    _STINTS,
    _CHANCES,
    _FOULS,
    _MATCHUPS,
    _INJURY_REPORTS,
    _LINEUPS,
    _REFEREES,
    _ROSTERS,
    _OVERRIDES,
    _PLAYERS,
    _PLAYER_SEASONS,
    _TEAMS,
    _COACHES,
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


def write_values(file: str, tables: str) -> str:
    """Write a context's values to a file, with the tables it names as text in the file's metadata."""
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
        ) TO {_file(file)} (FORMAT PARQUET, KV_METADATA {{tables: {_file(tables)}}})
    """


READ_VALUES = """
    SELECT feature, name, team_id, player_id, number, text, sample FROM read_parquet(?)
"""

READ_TABLES_NAMED = """
    SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = 'tables'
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

# G1 to G3. What each team came into a game with, the home team first: whether it played the night
# before, its games in the three days before, how far it came and across how many hours of clock, the
# height of tonight's arena, of its own, and of the highest arena it played at in the three days
# before. A team's own arena is the one most of its home games of the season are at. The games
# counted are its others of the same season, of any kind, that weren't postponed.
#
# The rows are of the games of some seasons before a day, the preseason's left out, and of the games
# named. The parameters are the first and last season, the day, and the games.
TEAM_CONTEXT = """
    WITH homes AS (
        SELECT team.team_id, team.season, mode(game.venue_elevation_ft) AS home_elevation_ft
        FROM known_team_schedule AS team
        JOIN known_schedule AS game ON game.game_id = team.game_id
        WHERE team.is_home AND NOT game.is_neutral_site AND game.venue_elevation_ft IS NOT NULL
        GROUP BY team.team_id, team.season
    )
    SELECT
        this.game_id,
        this.team_id,
        coalesce(this.is_back_to_back, FALSE) AS is_back_to_back,
        count(other.game_id) AS games_last_3_days,
        this.travel_miles,
        this.tz_shift_hours,
        game.venue_elevation_ft,
        homes.home_elevation_ft,
        max(played.venue_elevation_ft) AS recent_elevation_ft
    FROM known_team_schedule AS this
    JOIN known_schedule AS game ON game.game_id = this.game_id
    LEFT JOIN homes ON homes.team_id = this.team_id AND homes.season = this.season
    LEFT JOIN known_team_schedule AS other
        ON other.team_id = this.team_id
        AND other.season = this.season
        AND NOT other.is_postponed
        AND other.game_date BETWEEN this.game_date - 3 AND this.game_date - 1
    LEFT JOIN known_schedule AS played ON played.game_id = other.game_id
    WHERE (this.season BETWEEN ? AND ? AND this.game_date < ? AND this.season_type <> 'preseason')
        OR this.game_id IN (SELECT unnest(?))
    GROUP BY
        this.game_id, this.game_date, this.team_id, this.is_home, this.is_back_to_back, this.travel_miles,
        this.tz_shift_hours, game.venue_elevation_ft, homes.home_elevation_ft
    ORDER BY this.game_date, this.game_id, this.is_home DESC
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

# I3. Every stint a fit of player impact reads, of the seasons named, played before a day, the
# preseason's left out. A stint is one row: the game, the home five, the visiting five, and each
# team's possessions and points in it. Garbage time is left out by the design's rule: a stint that
# starts with a margin of $4 or more, later than $5 seconds into the game. Effort and rotations
# change there. A stint in which neither team had a possession says nothing and is left out too.
STINTS_TO_FIT = """
    SELECT
        game_id, home_player_ids, away_player_ids, home_possessions, home_points, away_possessions,
        away_points
    FROM known_stints
    WHERE season BETWEEN $1 AND $2
        AND season_type <> 'preseason'
        AND game_date < $3
        AND len(home_player_ids) = 5
        AND len(away_player_ids) = 5
        AND home_possessions + away_possessions > 0
        AND NOT (abs(start_margin) >= $4 AND start_seconds > $5)
    ORDER BY game_date, game_id, seq
"""

# I3. What each player did in the box scores of the same games a fit of player impact reads, a row a
# player: his games played, his seconds, and each count the box-score prior is built from.
BOX_TOTALS = """
    SELECT
        player_id, count(*) AS games, sum(seconds) AS seconds, sum(points), sum(fga), sum(fta),
        sum(fg3m), sum(oreb), sum(dreb), sum(ast), sum(stl), sum(blk), sum(tov), sum(pf)
    FROM known_player_games
    WHERE season BETWEEN $1 AND $2
        AND season_type <> 'preseason'
        AND game_date < $3
        AND status = 'played'
        AND seconds > 0
    GROUP BY player_id
    ORDER BY player_id
"""

# I3 and I4. The players a game's impact values are given for: everyone on either roster, and
# everyone who played for either team in the seasons named before a day. A team's usual lineup is
# made of the second kind.
PLAYERS_OF_THE_TEAMS = """
    SELECT roster.team_id, roster.player_id
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    WHERE game.game_id = $1
    UNION
    SELECT line.team_id, line.player_id
    FROM known_schedule AS game
    JOIN known_player_games AS line ON line.team_id IN (game.home_team_id, game.away_team_id)
    WHERE game.game_id = $1
        AND line.season BETWEEN $2 AND $3
        AND line.season_type <> 'preseason'
        AND line.game_date < $4
        AND line.status = 'played'
        AND line.seconds > 0
    ORDER BY ALL
"""

# I4. The seconds each player played in each of a team's games of the seasons named before a day,
# oldest game first, for the two teams of one game. It is who a team's rating was earned with.
MINUTES_BEHIND_A_RATING = """
    SELECT line.team_id, line.game_id, line.season, line.player_id, line.seconds
    FROM known_schedule AS game
    JOIN known_player_games AS line ON line.team_id IN (game.home_team_id, game.away_team_id)
    WHERE game.game_id = $1
        AND line.season BETWEEN $2 AND $3
        AND line.season_type <> 'preseason'
        AND line.game_date < $4
        AND line.status = 'played'
        AND line.seconds > 0
    ORDER BY line.team_id, line.game_date, line.game_id, line.player_id
"""

# A1 and A2. Who was available.

# A3. An absence of this many games in a row or more is one a player returns from.
RETURN_AFTER = 3


def was_available(line: str) -> str:
    """Whether a box score line, under the name ``line``, is of a player who was available: he
    played, or he dressed and sat by the coach's decision. One who dressed and sat for any other
    reason the box score gives, such as an injury, was not. A line with no reason is of a player who
    dressed and never came on, and counts as the coach's decision."""
    return f"""(
        {line}.status = 'played'
        OR ({line}.status = 'dnp_coach' AND coalesce({line}.status_reason ILIKE 'DNP - Coach%', TRUE))
    )"""


# A1 and A2. What the injury report said of each player going into a game, and what he had done in
# the games before it. One set of steps answers for tonight's game and for the past games a fit learns
# from, so the two can't come apart.
#
# The first four parameters are lists of one length: a game, a name for a moment before it, that
# moment, and a word for how long before the tip it is, which is handed back untouched. The fifth is a
# number of days. Tonight's game is asked about at the cutoff, and a past game at the cutoff of each
# run. Every game a player may have played last is also asked about at its tip, under the name 'tip'.
#
# - Who is asked about: where a game's result is known, every player on either team's list in its box
#   score, played or not. Where it isn't, every player on either team's roster as it was known at the
#   cutoff.
# - His status: the latest report is the last one printed at or before the moment that lists any game
#   of the game's date. A report lists a player, lists his team as not yet submitted, or leaves both
#   out, and a team with nobody to list isn't in it at all, so a player it leaves out is not listed.
#   With no report, his status is no_report. A row whose name matched no player is passed over.
# - games_missed: how many of his games in a row he wasn't available for, going into this one. His
#   games are the box scores of this season that list him, the preseason's left out.
# - played_through: he was available in the last of those games, the final report before its tip had
#   him as doubtful, questionable or probable, and it was within the number of days given.
# - games_back, absence_games and level_before (A3): his last return this season from an absence of
#   RETURN_AFTER games or more. games_back is which game back this one is, if he plays it: 1 for the
#   first game after the absence, 2 for the one after he has been available for one more, and so on.
#   absence_games is how many games the absence was, and level_before the minutes he had averaged in
#   the season's games he played before it. All three are missing for a player with no such return.
#   One whose absence has reached RETURN_AFTER games going into this one is in his first game back.
_STATUS_AND_HISTORY = f"""
    WITH asked AS (
        SELECT unnest(?) AS game_id, unnest(?) AS label, unnest(?) AS at, unnest(?) AS ahead
    ),
    moments AS (
        SELECT asked.game_id, asked.label, asked.at, asked.ahead, game.game_date, game.season
        FROM asked
        JOIN known_schedule AS game ON game.game_id = asked.game_id
    ),
    games AS (
        SELECT DISTINCT game_id, game_date, season FROM moments
    ),
    printed AS (
        SELECT DISTINCT listed.game_date, report.report_at
        FROM known_injury_reports AS report
        JOIN known_schedule AS listed ON listed.game_id = report.game_id
        WHERE listed.game_date IN (SELECT game_date FROM games)
    ),
    latest AS (
        SELECT moments.game_id, moments.label, max(printed.report_at) AS report_at
        FROM moments
        LEFT JOIN printed ON printed.game_date = moments.game_date AND printed.report_at <= moments.at
        GROUP BY moments.game_id, moments.label
    ),
    lines AS (
        SELECT report_at, game_id, team_id, player_id, status, reason_category
        FROM known_injury_reports
        WHERE game_id IN (SELECT game_id FROM games)
    ),
    unfiled AS (
        SELECT DISTINCT report_at, game_id, team_id FROM lines WHERE status = 'not_submitted'
    ),
    listed AS (
        SELECT
            report_at, game_id, team_id, player_id,
            min(status) AS status, min(reason_category) AS reason_category
        FROM lines
        WHERE status <> 'not_submitted' AND player_id IS NOT NULL
        GROUP BY report_at, game_id, team_id, player_id
    ),
    people AS (
        SELECT box.game_id, box.team_id, box.player_id
        FROM known_player_games AS box
        WHERE box.game_id IN (SELECT game_id FROM games)
        UNION ALL
        SELECT game.game_id, roster.team_id, roster.player_id
        FROM known_schedule AS game
        JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
        WHERE game.game_id IN (SELECT game_id FROM games)
            AND game.game_id NOT IN (SELECT game_id FROM known_games)
    ),
    stood AS (
        SELECT
            moments.game_id, moments.label, moments.ahead, people.team_id, people.player_id,
            CASE
                WHEN latest.report_at IS NULL THEN 'no_report'
                WHEN listed.status IS NOT NULL THEN listed.status
                WHEN unfiled.team_id IS NOT NULL THEN 'not_submitted'
                ELSE 'not_listed'
            END AS status,
            listed.reason_category,
            latest.report_at
        FROM moments
        JOIN latest ON latest.game_id = moments.game_id AND latest.label = moments.label
        JOIN people ON people.game_id = moments.game_id
        LEFT JOIN listed
            ON listed.report_at = latest.report_at
            AND listed.game_id = people.game_id
            AND listed.team_id = people.team_id
            AND listed.player_id = people.player_id
        LEFT JOIN unfiled
            ON unfiled.report_at = latest.report_at
            AND unfiled.game_id = people.game_id
            AND unfiled.team_id = people.team_id
    ),
    appearances AS (
        SELECT
            past.player_id, past.season, past.game_id, past.game_date,
            {was_available("past")} AS was_available, past.seconds,
            coalesce(past.is_starter, FALSE) AS started
        FROM known_player_games AS past
        WHERE past.season IN (SELECT season FROM games) AND past.season_type <> 'preseason'
        UNION ALL
        SELECT people.player_id, games.season, people.game_id, games.game_date, NULL, NULL, NULL
        FROM people
        JOIN games ON games.game_id = people.game_id
        WHERE people.game_id NOT IN (SELECT game_id FROM known_games)
    ),
    in_order AS (
        SELECT
            player_id, season, game_id, game_date, was_available,
            row_number() OVER his_games AS place,
            lag(game_id) OVER his_games AS last_game_id,
            lag(game_date) OVER his_games AS last_date,
            lag(was_available) OVER his_games AS played_last,
            avg(seconds) FILTER (WHERE seconds > 0) OVER (
                his_games ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
            ) / 60.0 AS usual_minutes,
            last_value(CASE WHEN seconds > 0 THEN started END IGNORE NULLS) OVER (
                his_games ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
            ) AS started_last
        FROM appearances
        WINDOW his_games AS (PARTITION BY player_id, season ORDER BY game_date, game_id)
    ),
    counted AS (
        SELECT
            game_id, player_id, season, game_date, was_available, last_game_id, last_date, played_last,
            usual_minutes, started_last,
            place - 1 - coalesce(
                max(CASE WHEN was_available THEN place END) OVER before_it,
                0
            ) AS games_missed,
            count(*) FILTER (WHERE was_available) OVER before_it AS available_before
        FROM in_order
        WINDOW before_it AS (
            PARTITION BY player_id, season ORDER BY game_date, game_id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        )
    ),
    returned AS (
        SELECT
            *,
            was_available AND games_missed >= {RETURN_AFTER} AS came_back
        FROM counted
    ),
    history AS (
        SELECT
            game_id, player_id, last_game_id, last_date, played_last, usual_minutes, games_missed,
            CASE
                WHEN games_missed >= {RETURN_AFTER} THEN 1
                ELSE available_before + 1 - last_value(
                    CASE WHEN came_back THEN available_before END IGNORE NULLS
                ) OVER before_it
            END AS games_back,
            CASE
                WHEN games_missed >= {RETURN_AFTER} THEN games_missed
                ELSE last_value(CASE WHEN came_back THEN games_missed END IGNORE NULLS) OVER before_it
            END AS absence_games,
            CASE
                WHEN games_missed >= {RETURN_AFTER} THEN usual_minutes
                ELSE last_value(CASE WHEN came_back THEN usual_minutes END IGNORE NULLS) OVER before_it
            END AS level_before,
            CASE
                WHEN games_missed >= {RETURN_AFTER} THEN started_last
                ELSE last_value(CASE WHEN came_back THEN started_last END IGNORE NULLS) OVER before_it
            END AS started_before
        FROM returned
        WINDOW before_it AS (
            PARTITION BY player_id, season ORDER BY game_date, game_id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        )
    ),
    each AS (
        SELECT
            stood.game_id, stood.label, stood.ahead, stood.team_id, stood.player_id, stood.status,
            stood.reason_category, stood.report_at,
            coalesce(history.games_missed, 0) AS games_missed,
            coalesce(
                history.played_last
                AND final.status IN ('doubtful', 'questionable', 'probable')
                AND history.last_date >= games.game_date - CAST(? AS INTEGER),
                FALSE
            ) AS played_through,
            coalesce(side.is_back_to_back, FALSE) AS second_night,
            history.usual_minutes, history.games_back, history.absence_games, history.level_before,
            history.started_before
        FROM stood
        JOIN games ON games.game_id = stood.game_id
        LEFT JOIN known_team_schedule AS side
            ON side.game_id = stood.game_id AND side.team_id = stood.team_id
        LEFT JOIN history ON history.game_id = stood.game_id AND history.player_id = stood.player_id
        LEFT JOIN stood AS final
            ON final.game_id = history.last_game_id
            AND final.label = 'tip'
            AND final.player_id = stood.player_id
        WHERE stood.label <> 'tip'
    )
"""

# A1, A3 and A4. Each asked player's status and history, for the games asked about under names other
# than 'tip', with whether the game is the second night of a back-to-back for his team, the minutes he
# has averaged in the season's games he played before it, and his last return from an absence: which
# game back this is, how long the absence was, his level before it, and whether he started the last
# game he played before it.
STATUS_AND_HISTORY = f"""
    {_STATUS_AND_HISTORY}
    SELECT
        game_id, team_id, player_id, status, reason_category, report_at, games_missed, played_through,
        second_night, usual_minutes, games_back, absence_games, level_before, started_before
    FROM each
    ORDER BY game_id, label, team_id, player_id
"""

# A2. How often players were available, counted by everything the chance of playing is fitted on: how
# long before the tip, the status, the reason's category, the games missed in a row, up to the number
# given, whether he had played through a listing, whether it was a second night, and on a second
# night how many of the minutes given his usual minutes reached.
#
# Two kinds of player are counted under themselves as well, since each has an adjustment of his own:
# one whose listing left him in doubt, as doubtful, questionable or probable, who is counted under
# his team too, and one on a second night whose team hadn't yet filed for it, if he was available for
# his last game. The parameters are STATUS_AND_HISTORY's, then the number of games, then the list of
# minutes.
WHO_PLAYED = f"""
    {_STATUS_AND_HISTORY}
    SELECT
        each.ahead, each.status, each.reason_category, least(each.games_missed, CAST(? AS INTEGER)) AS missed,
        each.played_through, each.second_night,
        CASE
            WHEN each.second_night
            THEN len(list_filter(CAST(? AS DOUBLE[]), lambda minutes: minutes <= each.usual_minutes))
            ELSE 0
        END AS minutes_reached,
        CASE WHEN each.status IN ('doubtful', 'questionable', 'probable') THEN each.team_id END AS team,
        CASE
            WHEN each.status IN ('doubtful', 'questionable', 'probable') THEN each.player_id
            WHEN each.second_night AND each.status IN ('not_submitted', 'no_report') AND each.games_missed = 0
            THEN each.player_id
        END AS player,
        count(*) AS players,
        count(*) FILTER (WHERE {was_available("box")}) AS available
    FROM each
    JOIN known_player_games AS box
        ON box.game_id = each.game_id AND box.team_id = each.team_id AND box.player_id = each.player_id
    GROUP BY ALL
    ORDER BY ALL
"""

# The sum of some players' levels, each a number of minutes with a fraction. A sum of fractions can
# differ in its last digit with the order they are added in, which DuckDB doesn't keep. So each level
# is first held to a millionth of a minute as a decimal, and decimals add exactly in any order.
_EXACT_LEVELS = "sum(CAST(level AS DECIMAL(18, 6)))"

# A1 and A3. What players played in the games they played, against what they had been playing, for
# the share of his minutes a player plays through a listing and in his first games back. Each row is
# counted under the status he had at a moment, the reason's category, and, for a player within a
# number of games of a return, which game back it was and the band of the absence's length. Each group
# has its player-games, their minutes and their levels. A player's level is the minutes he had
# averaged before the absence in his first games back, and before the game otherwise. A row whose
# level is below a least one is left out, since its share would say little. A group in a ramp also
# has how many of its player-games were of a player who started the last game he played before the
# absence, and in how many of those he started. The minutes come as whole seconds and the levels as
# an exact sum, as _EXACT_LEVELS says.
#
# The parameters are STATUS_AND_HISTORY's, then the number of games back a ramp runs, the list of the
# absence bands' first lengths, and the least level.
MINUTES_BY_STANDING = f"""
    {_STATUS_AND_HISTORY},
    chosen AS (
        SELECT
            CAST(? AS INTEGER) AS ramp_games,
            CAST(? AS INTEGER[]) AS absence_starts,
            CAST(? AS DOUBLE) AS least_level
    ),
    measured AS (
        SELECT
            each.status, each.reason_category,
            each.games_back <= chosen.ramp_games AS in_ramp,
            each.games_back, each.absence_games, chosen.absence_starts,
            CASE
                WHEN each.games_back <= chosen.ramp_games THEN each.level_before
                ELSE each.usual_minutes
            END AS level,
            box.seconds,
            coalesce(each.started_before, FALSE) AS started_before,
            coalesce(box.is_starter, FALSE) AS started
        FROM each
        CROSS JOIN chosen
        JOIN known_player_games AS box
            ON box.game_id = each.game_id AND box.team_id = each.team_id AND box.player_id = each.player_id
        WHERE box.seconds > 0
    )
    SELECT
        status, reason_category,
        CASE WHEN in_ramp THEN games_back END AS game_back,
        CASE WHEN in_ramp THEN len(list_filter(absence_starts, lambda start: start <= absence_games)) END
            AS absence_band,
        count(*) AS games, sum(seconds) AS seconds, {_EXACT_LEVELS} AS levels,
        count(*) FILTER (WHERE in_ramp AND started_before) AS starters,
        count(*) FILTER (WHERE in_ramp AND started_before AND started) AS started
    FROM measured
    WHERE level >= (SELECT least_level FROM chosen)
    GROUP BY ALL
    ORDER BY ALL
"""

# A1. The games on the schedule for one date.
GAMES_ON = """
    SELECT game_id FROM known_schedule WHERE game_date = ? ORDER BY game_id
"""

# A1 and A2. The finished games of some seasons before a day, oldest first, with each one's date and
# tip. The parameters are the first and last season and the day.
GAMES_BEFORE = """
    SELECT game_id, game_date, tip_at
    FROM known_games
    WHERE season BETWEEN ? AND ?
        AND season_type <> 'preseason'
        AND game_date < ?
        AND tip_at IS NOT NULL
    ORDER BY game_date, game_id
"""

# A5. What the NBA's lineups file said of one game at the cutoff: every row of the latest version of
# each team's entry. The lineup a game was played with is the box score's, and is left out.
POSTED_LINEUPS = """
    SELECT team_id, player_id, lineup_type, is_starter, is_active
    FROM known_lineups
    WHERE game_id = ? AND lineup_type <> 'actual'
    QUALIFY known_at = max(known_at) OVER (PARTITION BY team_id)
    ORDER BY team_id, player_id
"""

# A5. Of the players who dressed in the games of some seasons before a day, the preseason's left out:
# how many there were, and how many of them were available. The parameters are the first and last
# season and the day.
DRESSED_AND_AVAILABLE = f"""
    SELECT count(*), count(*) FILTER (WHERE {was_available("line")})
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.status IN ('played', 'dnp_coach')
"""

# A6. The availability override that applies to each player on the two rosters of one game, and
# whether the team's posted lineup has overtaken it.
#
# - An override applies to the game if it names the game, or names none and doesn't expire before the
#   tip. One that names the game outranks one that doesn't, and between two alike the later entry
#   stands, which is how a new entry replaces an old one.
# - It is overtaken if the lineups file changed what it says of the player after the override was
#   entered: whether he is active, or whether he is in a confirmed five. What the file said before
#   the entry was there for the user to see.
AVAILABILITY_OVERRIDES = """
    WITH said AS (
        SELECT
            player_id, known_at, is_active,
            lineup_type = 'confirmed' AND coalesce(is_starter, FALSE) AS is_confirmed_starter
        FROM known_lineups
        WHERE game_id = $1 AND lineup_type <> 'actual'
    ),
    changes AS (
        SELECT
            player_id, known_at, is_active, is_confirmed_starter,
            row(is_active, is_confirmed_starter) IS DISTINCT FROM lag(row(is_active, is_confirmed_starter))
                OVER (PARTITION BY player_id ORDER BY known_at) AS is_change
        FROM said
    ),
    posted AS (
        SELECT
            player_id,
            max(known_at) FILTER (WHERE is_change) AS changed_at,
            arg_max(is_active IS NOT NULL OR is_confirmed_starter, known_at) AS says_something
        FROM changes
        GROUP BY player_id
    ),
    applying AS (
        SELECT roster.team_id, roster.player_id, override.value, override.entered_at
        FROM known_schedule AS game
        JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
        JOIN known_overrides AS override ON override.player_id = roster.player_id
        WHERE game.game_id = $1
          AND override.override_type = 'availability'
          AND override.value BETWEEN 0 AND 1
          AND (
              override.game_id = game.game_id
              OR (override.game_id IS NULL AND (game.tip_at IS NULL OR override.expires_at >= game.tip_at))
          )
        QUALIFY row_number() OVER (
            PARTITION BY roster.player_id
            ORDER BY override.game_id IS NOT NULL DESC, override.entered_at DESC, override.override_id DESC
        ) = 1
    )
    SELECT
        applying.team_id, applying.player_id, applying.value,
        coalesce(posted.says_something AND posted.changed_at > applying.entered_at, FALSE) AS is_overtaken
    FROM applying
    LEFT JOIN posted USING (player_id)
    ORDER BY applying.team_id, applying.player_id
"""

# A6. The starter override that applies to each player on the two rosters of one game, 1 for starts and
# 0 for comes off the bench, and whether his team's confirmed five has overtaken it. An override
# applies, and one outranks another, as with a chance of playing. It is overtaken if the team
# confirmed its five after the entry, or changed the one it had confirmed: a confirmed five settles
# every place, whether or not it names the player.
STARTER_OVERRIDES = """
    WITH fives AS (
        SELECT
            team_id, known_at,
            list(player_id ORDER BY player_id)
                FILTER (WHERE lineup_type = 'confirmed' AND coalesce(is_starter, FALSE)) AS five
        FROM known_lineups
        WHERE game_id = $1 AND lineup_type <> 'actual'
        GROUP BY team_id, known_at
    ),
    changes AS (
        SELECT
            team_id, known_at, five,
            five IS DISTINCT FROM lag(five) OVER (PARTITION BY team_id ORDER BY known_at) AS is_change
        FROM fives
    ),
    settled AS (
        SELECT
            team_id,
            max(known_at) FILTER (WHERE is_change) AS changed_at,
            arg_max(five IS NOT NULL, known_at) AS is_confirmed
        FROM changes
        GROUP BY team_id
    ),
    applying AS (
        SELECT roster.team_id, roster.player_id, override.value, override.entered_at
        FROM known_schedule AS game
        JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
        JOIN known_overrides AS override ON override.player_id = roster.player_id
        WHERE game.game_id = $1
          AND override.override_type = 'starter'
          AND override.value IN (0, 1)
          AND (
              override.game_id = game.game_id
              OR (override.game_id IS NULL AND (game.tip_at IS NULL OR override.expires_at >= game.tip_at))
          )
        QUALIFY row_number() OVER (
            PARTITION BY roster.player_id
            ORDER BY override.game_id IS NOT NULL DESC, override.entered_at DESC, override.override_id DESC
        ) = 1
    )
    SELECT
        applying.team_id, applying.player_id, applying.value,
        coalesce(settled.is_confirmed AND settled.changed_at > applying.entered_at, FALSE) AS is_overtaken
    FROM applying
    LEFT JOIN settled USING (team_id)
    ORDER BY applying.team_id, applying.player_id
"""

# C12. For each player on a roster of the games named: every game he played of the games' season
# and the one before, the preseason's left out, oldest first, with its season, his seconds and his
# counts in the order of swish.features.box_rates.STATS. A line that lacks one of the counts is left
# out. A player with no such game has one row, with no season in it.
BOX_LINES_OF_ROSTERS = """
    SELECT
        game.game_id, roster.team_id, roster.player_id, line.season, line.seconds,
        line.points, line.oreb + line.dreb, line.ast, line.fg3m, line.stl, line.blk, line.tov
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    LEFT JOIN known_player_games AS line
        ON line.player_id = roster.player_id
        AND line.season IN (game.season, game.season - 1)
        AND line.season_type <> 'preseason'
        AND line.seconds > 0
        AND line.points + line.oreb + line.dreb + line.ast + line.fg3m + line.stl + line.blk + line.tov
            IS NOT NULL
    WHERE game.game_id IN (SELECT unnest(?))
    ORDER BY game.game_id, roster.team_id, roster.player_id, line.game_date, line.game_id
"""

# C12. The league's minutes and counts over the games of some seasons before a day, the preseason's
# and the lines that lack a count left out. The parameters are the first and last season and the day.
LEAGUE_BOX_TOTALS = """
    SELECT
        sum(line.seconds) / 60.0, sum(line.points), sum(line.oreb + line.dreb), sum(line.ast),
        sum(line.fg3m), sum(line.stl), sum(line.blk), sum(line.tov)
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
        AND line.points + line.oreb + line.dreb + line.ast + line.fg3m + line.stl + line.blk + line.tov
            IS NOT NULL
"""

# C12. Every line of the league's box scores over the games of some seasons before a day, the
# preseason's and the lines that lack a count left out, oldest first: the player, the season, his
# minutes and his counts in the order of swish.features.box_rates.STATS. The parameters are the first
# and last season and the day.
LEAGUE_BOX_LINES = """
    SELECT
        line.player_id, line.season, line.seconds / 60.0,
        line.points, line.oreb + line.dreb, line.ast, line.fg3m, line.stl, line.blk, line.tov
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
        AND line.points + line.oreb + line.dreb + line.ast + line.fg3m + line.stl + line.blk + line.tov
            IS NOT NULL
    ORDER BY line.game_date, line.game_id, line.player_id
"""

# C12. The league's makes over the games of some seasons before a day, the preseason's and the lines
# that lack one of the three left out: its free throws, its twos and its threes. The parameters are
# the first and last season and the day.
LEAGUE_MAKES = """
    SELECT sum(line.ftm), sum(line.fgm - line.fg3m), sum(line.fg3m)
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
        AND line.ftm + line.fgm + line.fg3m IS NOT NULL
"""

# C1, C2, C3, C5 and C8: what a player does with a chance. The five shot zones, as in ref.codes, in the
# order the statements below give their counts.
SHOT_ZONES = ("restricted_area", "paint", "midrange", "corner_three", "above_break_three")
# A chance that began with the defense's rebound or a live turnover and ended within this many
# seconds is a transition chance, as E2 in the catalog has it. Any other is a half-court one.
TRANSITION_SECONDS = 8

A_SHOT = "chance.end_type IN ('made_fg', 'missed_fg')"
# The ways a chance is ended by somebody, as usage (C1) counts them: a field goal attempt, a trip to
# the line from a shooting foul, and a turnover.
ENDED_BY_SOMEBODY = f"""({A_SHOT} OR chance.end_type = 'turnover'
            OR (chance.end_type = 'free_throws' AND chance.is_shooting_foul))"""
IN_TRANSITION = f"""(chance.start_type IN ('defensive_rebound', 'live_turnover')
            AND chance.end_seconds - chance.start_seconds <= {TRANSITION_SECONDS})"""


def counted(margin: str, seconds: str) -> str:
    """What a rate of chances leaves out: a heave, and garbage time by the design's rule, a chance
    of a possession that began with a margin of ``margin`` or more, later than ``seconds`` into the
    game. The two are the statement's names for its parameters."""
    return f"""NOT chance.is_heave
            AND NOT (abs(chance.start_margin) >= {margin} AND chance.possession_start_seconds > {seconds})"""


# A trip to the line from a shooting foul on a shot that missed. It is no field goal attempt, and it
# has a shot value from the number of free throws.
A_FOULED_MISS = "(chance.end_type = 'free_throws' AND chance.is_shooting_foul)"
# The values a shot has, and the two-point zones away from the rim.
SHOT_VALUES = (2, 3)
RIM = "restricted_area"
OTHER_TWOS = ("paint", "midrange")


def _chance_counts() -> str:
    """The counts of some chances, as columns: the chances ended, the turnovers with a steal and the
    turnovers without one. Then for each zone the field goal attempts from it in the half court and
    in transition, a made shot that drew a foul among them. Then for each zone the attempts that
    drew no foul and how many of them went in. A fouled miss is in none of the zones' counts: it is
    no attempt, and most seasons' feeds give it no zone.

    Then the shooting fouls, for twos and then for threes: every try of that value, a fouled miss
    among them, the tries that drew a shooting foul, and the fouled tries that went in. Last, what
    says how much likelier a foul is at the rim than on another two: the made shots at the rim that
    drew a foul, and the fouled misses the feed puts at the rim and in the other two-point zones."""
    counts = [
        "count(*)",
        "count(*) FILTER (chance.end_type = 'turnover' AND chance.turnover_type = 'live')",
        "count(*) FILTER (chance.end_type = 'turnover' AND chance.turnover_type = 'dead')",
    ]
    for zone in SHOT_ZONES:
        shot = f"{A_SHOT} AND chance.zone = '{zone}'"
        counts.append(f"count(*) FILTER ({shot} AND NOT {IN_TRANSITION})")
        counts.append(f"count(*) FILTER ({shot} AND {IN_TRANSITION})")
    for zone in SHOT_ZONES:
        clean = f"{A_SHOT} AND chance.zone = '{zone}' AND NOT chance.is_shooting_foul"
        counts.append(f"count(*) FILTER ({clean})")
        counts.append(f"count(*) FILTER ({clean} AND chance.is_made)")
    for value in SHOT_VALUES:
        tried = f"({A_SHOT} OR {A_FOULED_MISS}) AND chance.shot_value = {value}"
        counts.append(f"count(*) FILTER ({tried})")
        counts.append(f"count(*) FILTER ({tried} AND chance.is_shooting_foul)")
        counts.append(
            f"count(*) FILTER ({tried} AND chance.is_shooting_foul AND {A_SHOT} AND chance.is_made)"
        )
    others = ", ".join(f"'{zone}'" for zone in OTHER_TWOS)
    missed = f"{A_FOULED_MISS} AND chance.shot_value = 2"
    counts.append(f"count(*) FILTER ({A_SHOT} AND chance.is_shooting_foul AND chance.zone = '{RIM}')")
    counts.append(f"count(*) FILTER ({missed} AND chance.zone = '{RIM}')")
    counts.append(f"count(*) FILTER ({missed} AND chance.zone IN ({others}))")
    return ",\n            ".join(counts)


# How many columns _chance_counts gives.
CHANCE_COUNTS = 3 + 4 * len(SHOT_ZONES) + 3 * len(SHOT_VALUES) + 3

# C2, C3, C5, C7 and C8. For each player on a roster of the games named: every game he played of the
# games' season and the two before, the preseason's left out, oldest first, with its season, the
# free throws he made and took in it by the box score, and what he did with the chances he ended in
# it, as _chance_counts has them. A game in which he ended none, or whose play-by-play isn't loaded,
# has no counts. A player with no such game has one row, with no season in it. The parameters are
# the games, and the margin and the seconds of the garbage-time rule.
CHANCE_COUNTS_OF_ROSTERS = f"""
    WITH tonight AS (
        SELECT game.game_id, game.season, roster.team_id, roster.player_id
        FROM known_schedule AS game
        JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
        WHERE game.game_id IN (SELECT unnest($1))
    ),
    counted AS (
        SELECT
            chance.game_id, chance.player_id,
            {_chance_counts()}
        FROM known_chances AS chance
        WHERE chance.player_id IN (SELECT player_id FROM tonight)
            AND chance.season_type <> 'preseason'
            AND {ENDED_BY_SOMEBODY}
            AND {counted("$2", "$3")}
        GROUP BY chance.game_id, chance.player_id
    )
    SELECT
        tonight.game_id, tonight.team_id, tonight.player_id, line.season, line.ftm, line.fta,
        counted.* EXCLUDE (game_id, player_id)
    FROM tonight
    LEFT JOIN known_player_games AS line
        ON line.player_id = tonight.player_id
        AND line.season BETWEEN tonight.season - 2 AND tonight.season
        AND line.season_type <> 'preseason'
        AND line.seconds > 0
    LEFT JOIN counted ON counted.game_id = line.game_id AND counted.player_id = line.player_id
    ORDER BY tonight.game_id, tonight.team_id, tonight.player_id, line.game_date, line.game_id
"""

# C1, C2, C3, C5 and C8. The league's chances over the games of some seasons before a day, the
# preseason's left out: the turnovers charged to a team and no player, and then what the players did
# with the chances they ended, as _chance_counts has them. The parameters are the first and last
# season, the day, and the margin and the seconds of the garbage-time rule.
LEAGUE_CHANCE_TOTALS = f"""
    WITH ended AS (
        SELECT chance.*
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {ENDED_BY_SOMEBODY}
            AND {counted("$4", "$5")}
    )
    SELECT
        (
            SELECT count(*)
            FROM ended AS chance
            WHERE chance.player_id IS NULL AND chance.end_type = 'turnover'
        ),
        players.*
    FROM (
        SELECT
            {_chance_counts()}
        FROM ended AS chance
        WHERE chance.player_id IS NOT NULL
    ) AS players
"""

# C2, C5 and C8, for the role prior. The same chances by the player who ended each: the player, and
# what he did with them, as _chance_counts has them. The parameters are those of
# LEAGUE_CHANCE_TOTALS.
CHANCE_TOTALS_BY_PLAYER = f"""
    SELECT
        chance.player_id,
        {_chance_counts()}
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.player_id IS NOT NULL
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$4", "$5")}
    GROUP BY chance.player_id
    ORDER BY chance.player_id
"""

# C7. The free throws the league made and took, by the box scores, over the games of some seasons
# before a day, the preseason's left out. The parameters are the first and last season and the day.
LEAGUE_FREE_THROWS = """
    SELECT sum(line.ftm), sum(line.fta)
    FROM known_player_games AS line
    WHERE line.season BETWEEN $1 AND $2
        AND line.season_type <> 'preseason'
        AND line.game_date < $3
"""

# C1. How many chances each player ended with each five he was on the floor in, game by game, over
# the games of some seasons before a day, the preseason's left out: the game, its season, the five
# on offense, the player and the count. A chance charged to the team is left out, and so is one
# with other than five on the floor. The parameters are the first and last season, the day, and the
# margin and the seconds of the garbage-time rule.
CHANCES_ENDED_BY_FIVES = f"""
    SELECT chance.game_id, chance.season, chance.offense_player_ids, chance.player_id, count(*)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND len(chance.offense_player_ids) = 5
        AND chance.player_id IS NOT NULL
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$4", "$5")}
    GROUP BY chance.game_date, chance.game_id, chance.season, chance.offense_player_ids, chance.player_id
    ORDER BY chance.game_date, chance.game_id, chance.offense_player_ids, chance.player_id
"""


def clean_by_zone(where: str = "") -> str:
    """For some field goal attempts that drew no foul, by zone: how many there were and how many
    went in. ``where`` is a test put before each zone's, ending in AND, for a statement whose rows
    aren't all such attempts."""
    counts = []
    for zone in SHOT_ZONES:
        counts.append(f"count(*) FILTER ({where}chance.zone = '{zone}')")
        counts.append(f"count(*) FILTER ({where}chance.zone = '{zone}' AND chance.is_made)")
    return ",\n        ".join(counts)


# C13. The field goal attempts that drew no foul, for each player and each game of some seasons
# before a day, the preseason's left out: the player, the season, the game, and for each zone his
# attempts and how many went in. Heaves and garbage time are left out. The parameters are the first
# and last season, the day, and the margin and the seconds of the garbage-time rule.
CLEAN_SHOTS_BY_GAME = f"""
    SELECT
        chance.player_id, chance.season, chance.game_id,
        {clean_by_zone()}
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_SHOT}
        AND NOT chance.is_shooting_foul
        AND chance.player_id IS NOT NULL
        AND {one_of("chance.zone", SHOT_ZONES)}
        AND {counted("$4", "$5")}
    GROUP BY chance.player_id, chance.season, chance.game_id
    ORDER BY chance.player_id, chance.season, chance.game_id
"""


def _shooter_counts() -> str:
    """For some made field goals, by zone: how many there were and how many were assisted."""
    counts = []
    for zone in SHOT_ZONES:
        made = f"chance.end_type = 'made_fg' AND chance.zone = '{zone}'"
        counts.append(f"count(*) FILTER ({made})")
        counts.append(f"count(*) FILTER ({made} AND chance.assist_player_id IS NOT NULL)")
    return ",\n            ".join(counts)


# F1 and F2. What each player did with the chances he ended beside each four teammates, over the
# games of some seasons before a day, the preseason's left out: the season, the five on offense
# from the lowest id up, the player, the chances he ended and how many were turnovers, his field
# goal attempts in the half court, how many of those were threes and how many at the rim, and for
# each zone his attempts that drew no foul and how many went in. Then, for F3, for each zone his
# made field goals and how many of them were assisted, as C4 counts them. A chance with other
# than five on offense, or ended by a player not among them, is left out, with heaves and garbage
# time. The parameters are the first and last season, the day, and the margin and the seconds of
# the garbage-time rule. SHOTS_BY_FIVES_AND_GAMES is the same for each game, whose id comes last (F7).
_A_SLOW_SHOT = f"{A_SHOT} AND {one_of('chance.zone', SHOT_ZONES)} AND NOT {IN_TRANSITION}"


def _shots_by_fives(more: str = "") -> str:
    """What each player did beside each four teammates, for each of the columns named besides."""
    return f"""
    WITH ended AS (
        SELECT chance.*, list_sort(chance.offense_player_ids) AS five
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {ENDED_BY_SOMEBODY}
            AND chance.player_id IS NOT NULL
            AND len(list_distinct(chance.offense_player_ids)) = 5
            AND list_contains(chance.offense_player_ids, chance.player_id)
            AND {counted("$4", "$5")}
    )
    SELECT
        chance.season, chance.five[1], chance.five[2], chance.five[3], chance.five[4], chance.five[5],
        chance.player_id,
        count(*),
        count(*) FILTER (chance.end_type = 'turnover'),
        count(*) FILTER ({_A_SLOW_SHOT}),
        count(*) FILTER ({_A_SLOW_SHOT} AND chance.shot_value = 3),
        count(*) FILTER ({_A_SLOW_SHOT} AND chance.zone = '{RIM}'),
        {clean_by_zone(f"{A_SHOT} AND NOT chance.is_shooting_foul AND ")},
        {_shooter_counts()}{more}
    FROM ended AS chance
    GROUP BY ALL
    ORDER BY ALL
"""


SHOTS_BY_FIVES = _shots_by_fives()
SHOTS_BY_FIVES_AND_GAMES = _shots_by_fives(", chance.game_id")

# F3. What each player did for his teammates in each of some seasons before a day, the preseason's
# left out: the season, the player, his teammates' made field goals while he was on the floor and
# how many of them he assisted, as C9 counts them. Heaves and garbage time are left out. The
# parameters are those of SHOTS_BY_FIVES.
ASSISTS_BY_SEASON = f"""
    SELECT
        chance.season, on_floor.player_id,
        count(*) FILTER (chance.player_id IS DISTINCT FROM on_floor.player_id),
        count(*) FILTER (chance.assist_player_id = on_floor.player_id)
    FROM known_chances AS chance, unnest(chance.offense_player_ids) AS on_floor(player_id)
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.end_type = 'made_fg'
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# C4, C9, C10, D3, D4, D6 and D7: who is credited beside the player who ended a chance. The zones a
# block is counted in, each with the zones it holds: the two kinds of three are one, as a three is
# seldom blocked.
BLOCK_ZONES = (
    ("restricted_area", ("restricted_area",)),
    ("paint", ("paint",)),
    ("midrange", ("midrange",)),
    ("three", ("corner_three", "above_break_three")),
)
# A missed field goal that somebody rebounded, a team's rebounds among them: one available to the
# ten on the floor. A miss the period ended on has none.
A_REBOUND = "(chance.end_type = 'missed_fg' AND chance.rebound_type IS NOT NULL)"


def _in(zones: tuple[str, ...]) -> str:
    return "chance.zone IN (" + ", ".join(f"'{zone}'" for zone in zones) + ")"


def _offense_counts(player: str) -> str:
    """What one of the five on offense is counted for over some field goal attempts: the makes of
    his teammates, the ones he assisted, the misses that were rebounded, and the ones he rebounded.
    ``player`` is the statement's name for him."""
    return f"""count(*) FILTER (chance.end_type = 'made_fg' AND chance.player_id IS DISTINCT FROM {player}),
            count(*) FILTER (chance.end_type = 'made_fg' AND chance.assist_player_id = {player}),
            count(*) FILTER ({A_REBOUND}),
            count(*) FILTER ({A_REBOUND} AND chance.rebound_type = 'offensive'
                AND chance.rebound_player_id = {player})"""


def _block_counts(blocked: str) -> list[str]:
    """For each of ``BLOCK_ZONES``, the missed field goals from it and how many of them were
    blocked, where ``blocked`` is the statement's test of that."""
    counts = []
    for _, zones in BLOCK_ZONES:
        missed = f"chance.end_type = 'missed_fg' AND {_in(zones)}"
        counts.append(f"count(*) FILTER ({missed})")
        counts.append(f"count(*) FILTER ({missed} AND {blocked})")
    return counts


# A try: a field goal attempt or a fouled miss, which is what a shooting foul is drawn on. And a
# shooting foul that a defender was charged with.
A_TRY = f"({A_SHOT} OR {A_FOULED_MISS})"
A_FOUL_CHARGED = "(chance.is_shooting_foul AND chance.foul_player_id IS NOT NULL)"


def _defense_counts(player: str) -> str:
    """What one of the five on defense is counted for over some chances that somebody ended: the
    misses that were rebounded and the ones he rebounded, for each of ``BLOCK_ZONES`` the misses
    from it and the ones he blocked, the chances and the ones he stole the ball in, and the tries
    and the ones he was charged with a shooting foul on."""
    counts = [
        f"count(*) FILTER ({A_REBOUND})",
        f"""count(*) FILTER ({A_REBOUND} AND chance.rebound_type = 'defensive'
                AND chance.rebound_player_id = {player})""",
        *_block_counts(f"chance.block_player_id = {player}"),
        "count(*)",
        f"count(*) FILTER (chance.steal_player_id = {player})",
        f"count(*) FILTER ({A_TRY})",
        f"count(*) FILTER ({A_TRY} AND chance.is_shooting_foul AND chance.foul_player_id = {player})",
    ]
    return ",\n            ".join(counts)


# How many columns each of the three gives.
SHOOTER_COUNTS = 2 * len(SHOT_ZONES)
OFFENSE_COUNTS = 4
DEFENSE_COUNTS = 2 + 2 * len(BLOCK_ZONES) + 4

# C4, C9, C10, D3, D4, D6 and D7. For each player on a roster of the games named: every game he
# played of the games' season and the two before, the preseason's left out, oldest first, with its
# season and three sets of counts over the game's chances that somebody ended, heaves and garbage
# time left out: of the shots he made, as _shooter_counts has them, of the chances he was on the
# floor for on offense, as _offense_counts has them, and of those he was on the floor for on
# defense, as _defense_counts has them. A game with none of a set, or whose play-by-play isn't loaded, has no
# counts for it. A player with no such game has one row, with no season in it. The parameters are
# the games, and the margin and the seconds of the garbage-time rule.
SHARE_COUNTS_OF_ROSTERS = f"""
    WITH tonight AS (
        SELECT game.game_id, game.season, roster.team_id, roster.player_id
        FROM known_schedule AS game
        JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
        WHERE game.game_id IN (SELECT unnest($1))
    ),
    ended AS (
        SELECT chance.*
        FROM known_chances AS chance
        WHERE chance.season >= (SELECT min(season) - 2 FROM tonight)
            AND chance.season <= (SELECT max(season) FROM tonight)
            AND chance.season_type <> 'preseason'
            AND {ENDED_BY_SOMEBODY}
            AND {counted("$2", "$3")}
    ),
    shooter AS (
        SELECT
            chance.game_id, chance.player_id,
            {_shooter_counts()}
        FROM ended AS chance
        WHERE chance.player_id IN (SELECT player_id FROM tonight)
        GROUP BY chance.game_id, chance.player_id
    ),
    offense AS (
        SELECT
            chance.game_id, on_floor.player_id,
            {_offense_counts("on_floor.player_id")}
        FROM ended AS chance, unnest(chance.offense_player_ids) AS on_floor(player_id)
        WHERE on_floor.player_id IN (SELECT player_id FROM tonight)
        GROUP BY chance.game_id, on_floor.player_id
    ),
    defense AS (
        SELECT
            chance.game_id, on_floor.player_id,
            {_defense_counts("on_floor.player_id")}
        FROM ended AS chance, unnest(chance.defense_player_ids) AS on_floor(player_id)
        WHERE on_floor.player_id IN (SELECT player_id FROM tonight)
        GROUP BY chance.game_id, on_floor.player_id
    )
    SELECT
        tonight.game_id, tonight.team_id, tonight.player_id, line.season,
        shooter.* EXCLUDE (game_id, player_id),
        offense.* EXCLUDE (game_id, player_id),
        defense.* EXCLUDE (game_id, player_id)
    FROM tonight
    LEFT JOIN known_player_games AS line
        ON line.player_id = tonight.player_id
        AND line.season BETWEEN tonight.season - 2 AND tonight.season
        AND line.season_type <> 'preseason'
        AND line.seconds > 0
    LEFT JOIN shooter ON shooter.game_id = line.game_id AND shooter.player_id = line.player_id
    LEFT JOIN offense ON offense.game_id = line.game_id AND offense.player_id = line.player_id
    LEFT JOIN defense ON defense.game_id = line.game_id AND defense.player_id = line.player_id
    ORDER BY tonight.game_id, tonight.team_id, tonight.player_id, line.game_date, line.game_id
"""

# C4, C9, C10, D3, D4, D6 and D7. The league's chances that somebody ended over the games of some
# seasons before a day, the preseason's, heaves and garbage time left out: the makes by zone and how
# many were assisted, as _shooter_counts has them. Then the misses that were rebounded, and how many
# of those a player of the offense got, the offense got as a team, a player of the defense got and
# the defense got as a team. Then for each of BLOCK_ZONES the misses from it and how many were
# blocked. Then the chances and how many had a steal, and the tries and how many drew a shooting
# foul that a defender was charged with. The parameters are the first and last season, the day,
# and the margin and the seconds of the garbage-time rule.
LEAGUE_SHARE_TOTALS = f"""
    SELECT
        {_shooter_counts()},
        count(*) FILTER ({A_REBOUND}),
        count(*) FILTER ({A_REBOUND} AND chance.rebound_type = 'offensive'),
        count(*) FILTER ({A_REBOUND} AND chance.rebound_type = 'team_offensive'),
        count(*) FILTER ({A_REBOUND} AND chance.rebound_type = 'defensive'),
        count(*) FILTER ({A_REBOUND} AND chance.rebound_type = 'team_defensive'),
        {", ".join(_block_counts("chance.block_player_id IS NOT NULL"))},
        count(*),
        count(*) FILTER (chance.steal_player_id IS NOT NULL),
        count(*) FILTER ({A_TRY}),
        count(*) FILTER ({A_TRY} AND {A_FOUL_CHARGED})
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$4", "$5")}
"""

# C4, C9, C10, D3, D4 and D6, for the role prior. The same chances by player: each player with the
# three sets of counts SHARE_COUNTS_OF_ROSTERS gives, over all of them: of the shots he made, of the
# chances he was on the floor for on offense, and of those he was on the floor for on defense. The
# parameters are those of LEAGUE_SHARE_TOTALS.
SHARE_TOTALS_BY_PLAYER = f"""
    WITH ended AS (
        SELECT chance.*
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {ENDED_BY_SOMEBODY}
            AND {counted("$4", "$5")}
    ),
    shooter AS (
        SELECT
            chance.player_id,
            {_shooter_counts()}
        FROM ended AS chance
        WHERE chance.player_id IS NOT NULL
        GROUP BY chance.player_id
    ),
    offense AS (
        SELECT
            on_floor.player_id,
            {_offense_counts("on_floor.player_id")}
        FROM ended AS chance, unnest(chance.offense_player_ids) AS on_floor(player_id)
        GROUP BY on_floor.player_id
    ),
    defense AS (
        SELECT
            on_floor.player_id,
            {_defense_counts("on_floor.player_id")}
        FROM ended AS chance, unnest(chance.defense_player_ids) AS on_floor(player_id)
        GROUP BY on_floor.player_id
    )
    SELECT
        everyone.player_id,
        shooter.* EXCLUDE (player_id),
        offense.* EXCLUDE (player_id),
        defense.* EXCLUDE (player_id)
    FROM (
        SELECT player_id FROM shooter
        UNION
        SELECT player_id FROM offense
        UNION
        SELECT player_id FROM defense
    ) AS everyone
    LEFT JOIN shooter ON shooter.player_id = everyone.player_id
    LEFT JOIN offense ON offense.player_id = everyone.player_id
    LEFT JOIN defense ON defense.player_id = everyone.player_id
    ORDER BY everyone.player_id
"""

# The field goal attempts the defenders' effects are fitted on (D1, D2, D5), counted for each season,
# each five on defense, each shooter and whether the chance was in transition: the season, the five
# defenders from the lowest id up, the shooter, whether it was in transition, the attempts, how many
# were threes, how many were at the rim, how many of those at the rim drew no foul, and how many of
# those went in. A chance with other than five defenders listed is left out, with heaves, garbage
# time and the preseason. The parameters are the first season and the last, the day the games are
# before, and the margin and the seconds of the garbage-time rule.
SHOTS_DEFENDED = f"""
    WITH shot AS (
        SELECT chance.*, list_sort(chance.defense_player_ids) AS five
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {A_SHOT}
            AND chance.player_id IS NOT NULL
            AND {one_of("chance.zone", SHOT_ZONES)}
            AND len(list_distinct(chance.defense_player_ids)) = 5
            AND {counted("$4", "$5")}
    )
    SELECT
        chance.season, chance.five[1], chance.five[2], chance.five[3], chance.five[4], chance.five[5],
        chance.player_id,
        {IN_TRANSITION} AS in_transition,
        count(*),
        count(*) FILTER (chance.shot_value = 3),
        count(*) FILTER (chance.zone = '{RIM}'),
        count(*) FILTER (chance.zone = '{RIM}' AND NOT chance.is_shooting_foul),
        count(*) FILTER (chance.zone = '{RIM}' AND NOT chance.is_shooting_foul AND chance.is_made)
    FROM shot AS chance
    GROUP BY ALL
    ORDER BY ALL
"""

# E4. The same field goal attempts, counted for each game and team with the ball as well: the
# season, the game, the team with the ball, the five defenders from the lowest id up, the shooter,
# whether it was in transition, the attempts, how many were threes and how many were at the rim.
# The parameters are SHOTS_DEFENDED's.
SHOTS_DEFENDED_BY_GAME = f"""
    WITH shot AS (
        SELECT chance.*, list_sort(chance.defense_player_ids) AS five
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {A_SHOT}
            AND chance.player_id IS NOT NULL
            AND {one_of("chance.zone", SHOT_ZONES)}
            AND len(list_distinct(chance.defense_player_ids)) = 5
            AND {counted("$4", "$5")}
    )
    SELECT
        chance.season, chance.game_id, chance.offense_team_id,
        chance.five[1], chance.five[2], chance.five[3], chance.five[4], chance.five[5],
        chance.player_id,
        {IN_TRANSITION} AS in_transition,
        count(*),
        count(*) FILTER (chance.shot_value = 3),
        count(*) FILTER (chance.zone = '{RIM}')
    FROM shot AS chance
    GROUP BY ALL
    ORDER BY ALL
"""

# B12. The minutes overrides that apply to each player on the two rosters of one game: a cap, a
# target, or one of each. The parameters are the game and the most minutes an override may give.
#
# An override applies as an availability override does: it names the game, or names none and doesn't
# expire before the tip. One that names the game outranks one that doesn't, and between two of one
# type the later entry stands. A value that isn't above zero and at most the game's length isn't one
# the form saves, and is passed over.
MINUTES_OVERRIDES = """
    SELECT roster.team_id, roster.player_id, override.override_type, override.value
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    JOIN known_overrides AS override ON override.player_id = roster.player_id
    WHERE game.game_id = $1
      AND override.override_type IN ('minutes_cap', 'minutes_target')
      AND override.value > 0
      AND override.value <= $2
      AND (
          override.game_id = game.game_id
          OR (override.game_id IS NULL AND (game.tip_at IS NULL OR override.expires_at >= game.tip_at))
      )
    QUALIFY row_number() OVER (
        PARTITION BY roster.player_id, override.override_type
        ORDER BY override.game_id IS NOT NULL DESC, override.entered_at DESC, override.override_id DESC
    ) = 1
    ORDER BY roster.team_id, roster.player_id, override.override_type
"""

# B1 and B2. For each player on a roster of the games named: every box score line that lists him, of
# the games' season and the one before, the preseason's left out, oldest first. A line has the
# seconds he played, none for a player who didn't, whether he started, and whether he was available.
# A line also has its game, its date and the team he was with. A player with no line yet has one row,
# with no game in it.
LINES_OF_ROSTERS = f"""
    SELECT
        game.game_id, roster.team_id, roster.player_id,
        line.game_id AS played_game_id, line.team_id AS played_for, line.season, line.game_date,
        coalesce(line.seconds, 0) AS seconds,
        coalesce(line.is_starter, FALSE) AS started,
        {was_available("line")} AS was_available
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    LEFT JOIN known_player_games AS line
        ON line.player_id = roster.player_id
        AND line.season IN (game.season, game.season - 1)
        AND line.season_type <> 'preseason'
    WHERE game.game_id IN (SELECT unnest(?))
    ORDER BY game.game_id, roster.team_id, roster.player_id, line.game_date, line.game_id
"""

# B3 and B4. Every line on some teams' lists in their games of some seasons before a day, the
# preseason's left out, oldest first: the seconds the player played, whether he started and whether he
# was available. The parameters are the teams, the first and last season, the day, and whether to give
# only the lines of players who weren't available. One statement says who was out of a game for the
# fit of the shifts and for the games restated tonight, so the two can't come apart.
LINES_OF_TEAMS = f"""
    SELECT
        line.team_id, line.game_id, line.season, line.player_id,
        coalesce(line.seconds, 0) AS seconds,
        coalesce(line.is_starter, FALSE) AS started,
        {was_available("line")} AS was_available
    FROM known_player_games AS line
    WHERE line.team_id IN (SELECT unnest(?))
        AND line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND (NOT ? OR NOT {was_available("line")})
    ORDER BY line.game_date, line.game_id, line.team_id, line.player_id
"""

# B1. Every line on every team's list in the games of some seasons before a day, the preseason's left
# out, oldest first: the seconds the player played, whether he was available, and the margin the game
# ended with, either way. The parameters are the first and last season and the day. The fit of who
# enters a game reads the whole league's.
LINES_OF_LEAGUE = f"""
    SELECT
        line.game_id, line.team_id, line.season, line.player_id,
        coalesce(line.seconds, 0) AS seconds,
        {was_available("line")} AS was_available,
        abs(game.home_score - game.away_score) AS margin
    FROM known_player_games AS line
    JOIN known_games AS game ON game.game_id = line.game_id
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
    ORDER BY line.game_date, line.game_id, line.team_id, line.player_id
"""

# B1. Every game a player played in some seasons before a day, the preseason's left out, with the
# mean of his minutes in the five games he played before it, of those seasons and the one before the
# first. A game with fewer earlier ones than the least asked for is left out. The parameters are the
# season before the first, the last season, the day, the least earlier games and the first season.
MINUTES_AGAINST_LAST_FIVE = """
    WITH played AS (
        SELECT line.player_id, line.game_date, line.game_id, line.season, line.seconds / 60.0 AS minutes
        FROM known_player_games AS line
        WHERE line.season BETWEEN ? AND ?
            AND line.season_type <> 'preseason'
            AND line.game_date < ?
            AND line.seconds > 0
    ), expected AS (
        SELECT season, minutes, avg(minutes) OVER earlier AS usual, count(*) OVER earlier AS games
        FROM played
        WINDOW earlier AS (
            PARTITION BY player_id ORDER BY game_date, game_id ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
        )
    )
    SELECT usual, minutes
    FROM expected
    WHERE games >= ? AND season >= ?
    ORDER BY usual, minutes
"""

# P1, P2 and P5. The seasons a fit that is kept for a week may read: those that were over before a
# day, which is the week's Monday. A season is over from 1 July of its second year, and not while a
# regular season game of it is still to be played, as known_player_seasons has it of the cutoff.
# Without this a fit read whatever the first cutoff of its week could see, and in the week of 1 July
# that is a season more on Wednesday than on Monday. The day is the statement's one parameter.
_SEASONS_OVER = """
    over AS (
        SELECT line.*
        FROM known_player_seasons AS line
        WHERE make_date(line.season + 1, 7, 1) < $1
            AND NOT EXISTS (
                SELECT 1
                FROM known_schedule AS game
                WHERE game.season = line.season
                    AND game.season_type = 'regular'
                    AND game.game_date >= $1
            )
    )
"""

# P5. Every player's first season on file with his draft and what he did in it, for the seasons that
# were over before a day: his overall pick, which an undrafted player has none of, his age, his
# minutes and his counts in the order of swish.features.box_rates.STATS. A player's first season on
# file is his first in the league where it is later than the first season the table holds, or is the
# year of his draft. Before that the table can't tell a rookie from a veteran.
ROOKIE_SEASONS = f"""
    WITH {_SEASONS_OVER},
    first AS (
        SELECT player_id, min(season) AS season FROM over GROUP BY player_id
    )
    SELECT
        line.season, player.draft_pick, line.age, line.minutes,
        line.points, line.rebounds, line.assists, line.threes, line.steals, line.blocks, line.turnovers
    FROM first
    JOIN over AS line USING (player_id, season)
    JOIN known_players AS player USING (player_id)
    WHERE (first.season > (SELECT min(season) FROM over) OR player.draft_year = first.season)
        AND line.minutes > 0
        AND line.points + line.rebounds + line.assists + line.threes + line.steals + line.blocks
            + line.turnovers IS NOT NULL
    ORDER BY line.season, first.player_id
"""

# P1, P2 and P5. Each player's minutes and counts in each season that was over before a day, in the
# order of swish.features.box_rates.STATS, a row a player. The code adds them up to the league's:
# they are fractions, and a sum of them made here could differ in its last digit from run to run.
SEASON_TOTALS = f"""
    WITH {_SEASONS_OVER}
    SELECT season, minutes, points, rebounds, assists, threes, steals, blocks, turnovers
    FROM over
    WHERE points + rebounds + assists + threes + steals + blocks + turnovers IS NOT NULL
    ORDER BY season, player_id
"""

# P1. Every pair of seasons on file that a player played one after the other, for the seasons that
# were over before a day: the later season, his age in it, whether the earlier was his first in the
# league, as ROOKIE_SEASONS tells one, then his minutes and counts in the earlier and his minutes and
# counts in the later, the counts in the order of swish.features.box_rates.STATS.
SEASON_PAIRS = f"""
    WITH {_SEASONS_OVER},
    first AS (
        SELECT player_id, min(season) AS season FROM over GROUP BY player_id
    )
    SELECT
        later.season, later.age,
        first.season = earlier.season AND (
            first.season > (SELECT min(season) FROM over)
            OR coalesce(player.draft_year = first.season, FALSE)
        ),
        earlier.minutes, earlier.points, earlier.rebounds, earlier.assists, earlier.threes,
        earlier.steals, earlier.blocks, earlier.turnovers,
        later.minutes, later.points, later.rebounds, later.assists, later.threes, later.steals,
        later.blocks, later.turnovers
    FROM over AS later
    JOIN over AS earlier
        ON earlier.player_id = later.player_id AND earlier.season = later.season - 1
    JOIN first ON first.player_id = later.player_id
    LEFT JOIN known_players AS player ON player.player_id = later.player_id
    WHERE earlier.minutes > 0
        AND later.minutes > 0
        AND earlier.points + earlier.rebounds + earlier.assists + earlier.threes + earlier.steals
            + earlier.blocks + earlier.turnovers IS NOT NULL
        AND later.points + later.rebounds + later.assists + later.threes + later.steals + later.blocks
            + later.turnovers IS NOT NULL
    ORDER BY later.season, later.player_id
"""

# P1. Each player on a roster of one game with his birth date, the number of seasons' totals the
# reader has of his, and whether the one before the game's season was his first in the league, as
# ROOKIE_SEASONS tells one. A player who isn't on file has no row.
AGES_OF_ROSTERS = """
    WITH seasons AS (
        SELECT player_id, count(*) AS seasons, min(season) AS first
        FROM known_player_seasons
        GROUP BY player_id
    )
    SELECT
        roster.team_id, roster.player_id, player.birth_date, coalesce(seasons.seasons, 0),
        coalesce(
            seasons.first = game.season - 1 AND (
                seasons.first > (SELECT min(season) FROM known_player_seasons)
                OR coalesce(player.draft_year = seasons.first, FALSE)
            ),
            FALSE
        )
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    JOIN known_players AS player ON player.player_id = roster.player_id
    LEFT JOIN seasons ON seasons.player_id = roster.player_id
    WHERE game.game_id = ?
    ORDER BY roster.team_id, roster.player_id
"""

# P2. Each season's totals of a player whose height and weight are on file, with them, for the
# seasons that were over before a day: the season, his height and weight, his minutes, and his
# counts in the order of swish.features.box_rates.STATS.
SEASONS_BY_SIZE = f"""
    WITH {_SEASONS_OVER}
    SELECT
        line.season, player.height_in, player.weight_lb, line.minutes,
        line.points, line.rebounds, line.assists, line.threes, line.steals, line.blocks, line.turnovers
    FROM over AS line
    JOIN known_players AS player USING (player_id)
    WHERE player.height_in IS NOT NULL
        AND player.weight_lb IS NOT NULL
        AND line.minutes > 0
        AND line.points + line.rebounds + line.assists + line.threes + line.steals + line.blocks
            + line.turnovers IS NOT NULL
    ORDER BY line.season, line.player_id
"""

# P2. Each player on a roster of one game with his height, weight and wingspan as they are on file. A
# player who isn't on file has no row.
SIZES_OF_ROSTERS = """
    SELECT roster.team_id, roster.player_id, player.height_in, player.weight_lb, player.wingspan_in
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    JOIN known_players AS player ON player.player_id = roster.player_id
    WHERE game.game_id = ?
    ORDER BY roster.team_id, roster.player_id
"""

# P4. What each player did over the games of some seasons before a day, the preseason's and the
# lines that lack a count left out: the player, his minutes and his counts in the order of
# swish.features.box_rates.STATS. The parameters are the first and last season and the day.
BOX_TOTALS_BY_PLAYER = """
    SELECT
        line.player_id, sum(line.seconds) / 60.0, sum(line.points), sum(line.oreb + line.dreb),
        sum(line.ast), sum(line.fg3m), sum(line.stl), sum(line.blk), sum(line.tov)
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
        AND line.points + line.oreb + line.dreb + line.ast + line.fg3m + line.stl + line.blk + line.tov
            IS NOT NULL
    GROUP BY line.player_id
    ORDER BY line.player_id
"""

# P4. Each player on a roster of one game with his listed position, which one who isn't on file has
# none of.
LISTED_POSITIONS_OF_ROSTERS = """
    SELECT roster.team_id, roster.player_id, player.position
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    LEFT JOIN known_players AS player ON player.player_id = roster.player_id
    WHERE game.game_id = ?
    ORDER BY roster.team_id, roster.player_id
"""

# P5. Each player on a roster of one game with what is on file of his draft and his birth date, and
# whether the reader has a season's totals of his. A player who isn't on file has no row.
DRAFTS_OF_ROSTERS = """
    SELECT
        roster.team_id, roster.player_id, player.draft_pick, player.birth_date,
        EXISTS (SELECT 1 FROM known_player_seasons AS line WHERE line.player_id = roster.player_id)
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    JOIN known_players AS player ON player.player_id = roster.player_id
    WHERE game.game_id = ?
    ORDER BY roster.team_id, roster.player_id
"""

# E6. Every personal foul of the regulation of the league's finished games of some seasons played
# before a day, the preseason's left out, in the order they were called: the game, the team and the
# player charged, the period, and the seconds from the tip. The parameters are the first and last
# season, the day, and the seconds of regulation.
TROUBLE_FOULS = """
    SELECT game_id, team_id, player_id, period, elapsed_seconds
    FROM known_fouls
    WHERE season BETWEEN $1 AND $2
        AND season_type <> 'preseason'
        AND game_date < $3
        AND elapsed_seconds <= $4
        AND period <= 4
    ORDER BY game_date, game_id, order_number, action_number
"""

# B13. Every stint of the regulation of two teams' finished games of some seasons, the preseason's
# left out, in the order they were played: the game, its season and day, the home team and the
# visitor, how far apart it ended, when the stint started and ended in seconds from the tip, the
# two fives, and the home team's margin as the stint started. The parameters are the first and last
# season, the two teams, and the seconds of regulation.
ROTATION_STINTS = """
    SELECT
        stints.game_id, stints.season, stints.game_date, games.home_team_id, games.away_team_id,
        abs(games.home_score - games.away_score) AS margin, stints.start_seconds, stints.end_seconds,
        stints.home_player_ids, stints.away_player_ids, stints.start_margin
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.season BETWEEN $1 AND $2
        AND stints.season_type <> 'preseason'
        AND (games.home_team_id IN ($3, $4) OR games.away_team_id IN ($3, $4))
        AND stints.start_seconds < $5
    ORDER BY stints.game_date, stints.game_id, stints.seq
"""

# B13. Who was available in each of the same games: the game, the team and the player.
ROTATION_AVAILABLE = f"""
    SELECT line.game_id, line.team_id, line.player_id
    FROM known_player_games AS line
    WHERE line.season BETWEEN $1 AND $2
        AND line.season_type <> 'preseason'
        AND line.team_id IN ($3, $4)
        AND {was_available("line")}
    ORDER BY line.game_id, line.team_id, line.player_id
"""

# B9. Every stint of the regulation of the league's finished games of some seasons played before a
# day, the preseason's left out, in the order they were played: the game, the home team and the
# visitor, when the stint started and ended in seconds from the tip, and the two fives. The
# parameters are the first and last season, the day, and the seconds of regulation.
BENCH_STINTS = """
    SELECT
        stints.game_id, games.home_team_id, games.away_team_id, stints.start_seconds, stints.end_seconds,
        stints.home_player_ids, stints.away_player_ids
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.season BETWEEN $1 AND $2
        AND stints.season_type <> 'preseason'
        AND stints.game_date < $3
        AND stints.start_seconds < $4
    ORDER BY stints.game_date, stints.game_id, stints.seq
"""

# B9. The score through the same games: when each possession of regulation began, in seconds from
# the tip, and the home team's margin then. The parameters are the same.
BENCH_MARGINS = """
    SELECT DISTINCT
        game_id, possession_start_seconds,
        CASE WHEN is_home_offense THEN start_margin ELSE -start_margin END AS home_margin
    FROM known_chances
    WHERE season BETWEEN $1 AND $2
        AND season_type <> 'preseason'
        AND game_date < $3
        AND possession_start_seconds < $4
    ORDER BY game_id, possession_start_seconds, home_margin
"""

# C6 and D7. A foul that isn't on a shot: a personal foul of the team without the ball that the feed
# doesn't call a shooting foul. An offensive foul is the offense's own, and a double foul is charged
# to both sides and gives nobody the ball or the line.
_NOT_OTHER_FOULS = ("shooting", "double_personal", "offensive", "charge", "offensive_off_the_ball")
AN_OTHER_FOUL = f"""(foul.team_id <> foul.offense_team_id
            AND {none_of("foul.sub_type", _NOT_OTHER_FOULS)})"""

# D7. An offensive foul, which the scorer charges as a turnover to the player who committed it, and
# the turnover it is among: one without a steal that a player was charged with.
AN_OFFENSIVE_FOUL = "foul.sub_type IN ('offensive', 'charge', 'offensive_off_the_ball')"
A_DEAD_TURNOVER = """(chance.end_type = 'turnover' AND chance.turnover_type = 'dead'
            AND chance.player_id IS NOT NULL)"""


def fouls_counted(margin: str, seconds: str) -> str:
    """What a rate of fouls leaves out: garbage time by the design's rule, as ``counted`` has it
    for a chance, by the possession the foul was in."""
    return f"NOT (abs(foul.start_margin) >= {margin} AND foul.possession_start_seconds > {seconds})"


# C6 and D7. For each player on the rosters of some games and each game he played of his game's
# season and the one before, the preseason's left out, oldest first: the chances his team had while
# he was on the floor and the fouls not on a shot he drew in them, the chances the opponents had
# while he was on the floor and the fouls not on a shot he was charged with in them, and the
# turnovers without a steal he was charged with and his offensive fouls. A chance is any but a heave
# or one in garbage time, whoever ended it or nobody. A player with no game has one row with no
# season. The parameters are the games, and the margin and the seconds of the garbage-time rule.
OTHER_FOULS_OF_ROSTERS = f"""
    WITH tonight AS (
        SELECT game.game_id, game.season, roster.team_id, roster.player_id
        FROM (SELECT DISTINCT unnest($1) AS game_id) AS asked
        JOIN known_schedule AS game ON game.game_id = asked.game_id
        JOIN known_rosters AS roster
            ON roster.team_id = game.home_team_id OR roster.team_id = game.away_team_id
    ),
    span AS (
        SELECT min(season) - 1 AS first_season, max(season) AS last_season
        FROM tonight
    ),
    players AS (
        SELECT DISTINCT player_id
        FROM tonight
    ),
    chances AS (
        SELECT chance.*
        FROM known_chances AS chance
        JOIN span ON chance.season BETWEEN span.first_season AND span.last_season
        WHERE chance.season_type <> 'preseason'
            AND {counted("$2", "$3")}
    ),
    on_offense AS (
        SELECT chance.game_id, on_floor.player_id, count(*) AS chances
        FROM chances AS chance
        CROSS JOIN unnest(chance.offense_player_ids) AS on_floor(player_id)
        JOIN players ON players.player_id = on_floor.player_id
        GROUP BY chance.game_id, on_floor.player_id
    ),
    on_defense AS (
        SELECT chance.game_id, on_floor.player_id, count(*) AS chances
        FROM chances AS chance
        CROSS JOIN unnest(chance.defense_player_ids) AS on_floor(player_id)
        JOIN players ON players.player_id = on_floor.player_id
        GROUP BY chance.game_id, on_floor.player_id
    ),
    lost AS (
        SELECT chance.game_id, chance.player_id, count(*) AS turnovers
        FROM chances AS chance
        WHERE {A_DEAD_TURNOVER}
        GROUP BY chance.game_id, chance.player_id
    ),
    fouls AS (
        SELECT foul.*
        FROM known_fouls AS foul
        JOIN span ON foul.season BETWEEN span.first_season AND span.last_season
        WHERE foul.season_type <> 'preseason'
            AND {fouls_counted("$2", "$3")}
    ),
    drawn AS (
        SELECT foul.game_id, foul.drawn_player_id AS player_id, count(*) AS fouls
        FROM fouls AS foul
        WHERE {AN_OTHER_FOUL} AND list_contains(foul.offense_player_ids, foul.drawn_player_id)
        GROUP BY foul.game_id, foul.drawn_player_id
    ),
    charged AS (
        SELECT foul.game_id, foul.player_id, count(*) AS fouls
        FROM fouls AS foul
        WHERE {AN_OTHER_FOUL} AND list_contains(foul.defense_player_ids, foul.player_id)
        GROUP BY foul.game_id, foul.player_id
    ),
    offensive AS (
        SELECT foul.game_id, foul.player_id, count(*) AS fouls
        FROM fouls AS foul
        WHERE {AN_OFFENSIVE_FOUL}
        GROUP BY foul.game_id, foul.player_id
    )
    SELECT
        tonight.game_id, tonight.team_id, tonight.player_id, line.season,
        on_offense.chances, drawn.fouls, on_defense.chances, charged.fouls, lost.turnovers, offensive.fouls
    FROM tonight
    LEFT JOIN known_player_games AS line
        ON line.player_id = tonight.player_id
        AND line.season BETWEEN tonight.season - 1 AND tonight.season
        AND line.season_type <> 'preseason'
        AND line.seconds > 0
    LEFT JOIN on_offense ON on_offense.game_id = line.game_id AND on_offense.player_id = line.player_id
    LEFT JOIN on_defense ON on_defense.game_id = line.game_id AND on_defense.player_id = line.player_id
    LEFT JOIN drawn ON drawn.game_id = line.game_id AND drawn.player_id = line.player_id
    LEFT JOIN charged ON charged.game_id = line.game_id AND charged.player_id = line.player_id
    LEFT JOIN lost ON lost.game_id = line.game_id AND lost.player_id = line.player_id
    LEFT JOIN offensive ON offensive.game_id = line.game_id AND offensive.player_id = line.player_id
    ORDER BY tonight.game_id, tonight.team_id, tonight.player_id, line.game_date, line.game_id
"""

# C6 and D7. The league's chances over the games of some seasons before a day, the preseason's,
# heaves and garbage time left out: how many there were, how many ended at the line with no
# shooting foul, as in the penalty, how many ended with the offense's own foul, and how many were
# turnovers without a steal charged to a player. The parameters are the first and last season, the
# day, and the margin and the seconds of the garbage-time rule.
LEAGUE_OTHER_CHANCES = f"""
    SELECT
        count(*),
        count(*) FILTER (chance.end_type = 'free_throws' AND NOT chance.is_shooting_foul),
        count(*) FILTER (chance.end_type = 'foul'),
        count(*) FILTER ({A_DEAD_TURNOVER})
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {counted("$4", "$5")}
"""

# C6 and D7. The league's fouls over the same games: how many weren't on a shot, how many of those
# the feed names a player of the five on offense as drawing and how many were charged to one of the
# five on defense, and how many offensive fouls there were. The parameters are the same.
LEAGUE_OTHER_FOULS = f"""
    SELECT
        count(*) FILTER ({AN_OTHER_FOUL}),
        count(*) FILTER ({AN_OTHER_FOUL} AND list_contains(foul.offense_player_ids, foul.drawn_player_id)),
        count(*) FILTER ({AN_OTHER_FOUL} AND list_contains(foul.defense_player_ids, foul.player_id)),
        count(*) FILTER ({AN_OFFENSIVE_FOUL})
    FROM known_fouls AS foul
    WHERE foul.season BETWEEN $1 AND $2
        AND foul.season_type <> 'preseason'
        AND foul.game_date < $3
        AND {fouls_counted("$4", "$5")}
"""

# C11. A player's touches and passes in each game the cameras counted them in.
_TOUCHED = """
    SELECT
        game_id, player_id,
        max(value) FILTER (WHERE stat_name = 'touches') AS touches,
        max(value) FILTER (WHERE stat_name = 'passes') AS passes
    FROM known_player_stats
    WHERE stat_group = 'tracking' AND stat_name IN ('touches', 'passes')
    GROUP BY game_id, player_id
"""

# C11. What the cameras counted of each player of a game's two rosters in each game he played of
# some seasons, the preseason's left out, oldest first: his team tonight, the season, his seconds,
# his touches and his passes. A game with no count of his touches is left out. The parameters are
# the game, and the first and last season.
TOUCHES_OF_ROSTERS = f"""
    SELECT roster.team_id, roster.player_id, line.season, line.seconds, touched.touches, touched.passes
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    JOIN known_player_games AS line ON line.player_id = roster.player_id
    JOIN ({_TOUCHED}) AS touched ON touched.game_id = line.game_id AND touched.player_id = line.player_id
    WHERE game.game_id = ?
        AND line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.seconds > 0
        AND touched.touches IS NOT NULL
    ORDER BY roster.team_id, roster.player_id, line.game_date, line.game_id
"""

# C11. The same of every player over each of some seasons before a day, added up: the player, the
# season, his seconds, his touches and his passes. The parameters are the first and last season
# and the day.
TOUCH_TOTALS = f"""
    SELECT
        line.player_id, line.season, sum(line.seconds), sum(touched.touches),
        sum(coalesce(touched.passes, 0))
    FROM known_player_games AS line
    JOIN ({_TOUCHED}) AS touched ON touched.game_id = line.game_id AND touched.player_id = line.player_id
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
        AND touched.touches IS NOT NULL
    GROUP BY line.player_id, line.season
    ORDER BY line.player_id, line.season
"""

# The players on the two rosters of a game, as they were known at the cutoff.
ROSTERS_OF = """
    SELECT roster.team_id, roster.player_id
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    WHERE game.game_id = ?
    ORDER BY roster.team_id, roster.player_id
"""

# P3. What each player did in the games he played of some seasons before a day, the preseason's left
# out: his seconds, his shots and the threes among them, his assists, his rebounds and his blocks.
# One row has his games of the newest season, which is the game's own, and another his games of the
# seasons before it, the earlier first, since the code counts a game of an earlier season for less.
# The parameters are the newest season, the first and newest season, and the day.
PLAYED_BY_PLAYER = """
    SELECT
        line.player_id, line.season = ? AS of_this_season,
        sum(line.seconds), sum(line.fga), sum(line.fg3a), sum(line.ast), sum(line.oreb + line.dreb),
        sum(line.blk)
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
        AND line.fga IS NOT NULL AND line.fg3a IS NOT NULL AND line.ast IS NOT NULL
        AND line.oreb IS NOT NULL AND line.dreb IS NOT NULL AND line.blk IS NOT NULL
    GROUP BY ALL
    ORDER BY ALL
"""

# B2. How many seconds the players of a role played at the high end, over the games of some seasons
# before a day: the starters, and those who came off the bench. The parameters are the share of a
# role's lines at or below the high end, the first and last season, and the day.
HIGH_SECONDS_BY_ROLE = """
    SELECT line.is_starter, quantile_disc(line.seconds, ?) AS high_seconds, count(*) AS lines
    FROM known_player_games AS line
    WHERE line.season BETWEEN ? AND ?
        AND line.season_type <> 'preseason'
        AND line.game_date < ?
        AND line.seconds > 0
    GROUP BY line.is_starter
    ORDER BY line.is_starter
"""

# B10. For each team of a game: whether it is the team's second night of a back-to-back, and how many
# games the team played in the three days before it. A third of them in four nights is two. Games of
# any kind count, the preseason's among them, as they do for the team's rest (G1).
TEAM_NIGHTS = """
    SELECT
        tonight.team_id, coalesce(tonight.is_back_to_back, FALSE) AS second_night,
        count(before.game_id) AS games_before
    FROM known_team_schedule AS tonight
    LEFT JOIN known_team_schedule AS before
        ON before.team_id = tonight.team_id
        AND before.game_date BETWEEN tonight.game_date - 3 AND tonight.game_date - 1
        AND NOT before.is_postponed
    WHERE tonight.game_id = ?
    GROUP BY ALL
    ORDER BY tonight.team_id
"""

# B10. What players played on each kind of night against what they had been playing, over the games of
# some seasons before a day, the preseason's left out. A player's level is the minutes he had averaged
# in the season's games he played before the night, and his role is whether he started the last game he
# played before it, as the feature gives it tonight: whether he started the night itself isn't known
# before the tip. Each group is the players' role, a band of their level, whether the night was the
# team's second of a back-to-back, and whether it was its third game in four nights, with the
# player-games, their minutes and their levels. A night below the first band, or a player's first game,
# is left out. What kind of night it was counts the team's games of any kind before it, the
# preseason's among them, though no preseason night is itself one of the nights. The minutes come as
# whole seconds and the levels as an exact sum, as _EXACT_LEVELS says. The parameters are the first
# and last season, twice, the day, and the list of the bands' starts.
MINUTES_BY_SCHEDULE = f"""
    WITH nights AS (
        SELECT
            game_id, team_id, coalesce(is_back_to_back, FALSE) AS second_night,
            count(*) OVER (
                PARTITION BY team_id ORDER BY game_date
                RANGE BETWEEN INTERVAL 3 DAYS PRECEDING AND INTERVAL 1 DAY PRECEDING
            ) >= 2 AS third_in_four
        FROM known_team_schedule
        WHERE season BETWEEN ? AND ? AND NOT is_postponed
    ),
    lines AS (
        SELECT
            line.game_id, line.team_id,
            lag(coalesce(line.is_starter, FALSE)) OVER (
                PARTITION BY line.player_id ORDER BY line.game_date, line.game_id
            ) AS started,
            line.seconds,
            avg(line.seconds) OVER (
                PARTITION BY line.player_id, line.season ORDER BY line.game_date, line.game_id
                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
            ) / 60.0 AS level
        FROM known_player_games AS line
        WHERE line.season BETWEEN ? AND ?
            AND line.season_type <> 'preseason'
            AND line.game_date < ?
            AND line.seconds > 0
    ),
    banded AS (
        SELECT
            lines.started,
            len(list_filter(CAST(? AS DOUBLE[]), lambda start: start <= lines.level)) AS band,
            coalesce(nights.second_night, FALSE) AS second_night,
            coalesce(nights.third_in_four, FALSE) AS third_in_four,
            lines.seconds, lines.level
        FROM lines
        LEFT JOIN nights ON nights.game_id = lines.game_id AND nights.team_id = lines.team_id
        WHERE lines.level IS NOT NULL AND lines.started IS NOT NULL
    )
    SELECT
        started, band, second_night, third_in_four, count(*) AS games, sum(seconds) AS seconds,
        {_EXACT_LEVELS} AS levels
    FROM banded
    WHERE band > 0
    GROUP BY ALL
    ORDER BY ALL
"""

# B10. What players played by how the game ended against what they had been playing, over the games
# of some seasons before a day, the preseason's left out. A player's level and his role are as in
# MINUTES_BY_SCHEDULE. Each group is the players' role, a band of their level and a band of the
# game's final margin, either way, with the player-games, their seconds and their levels. The
# parameters are the first and last season, the day, the list of the level bands' starts and the list
# of the margin bands' starts.
MINUTES_BY_MARGIN = f"""
    WITH lines AS (
        SELECT
            line.game_id,
            lag(coalesce(line.is_starter, FALSE)) OVER (
                PARTITION BY line.player_id ORDER BY line.game_date, line.game_id
            ) AS started,
            line.seconds,
            avg(line.seconds) OVER (
                PARTITION BY line.player_id, line.season ORDER BY line.game_date, line.game_id
                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
            ) / 60.0 AS level
        FROM known_player_games AS line
        WHERE line.season BETWEEN ? AND ?
            AND line.season_type <> 'preseason'
            AND line.game_date < ?
            AND line.seconds > 0
    ),
    banded AS (
        SELECT
            lines.started,
            len(list_filter(CAST(? AS DOUBLE[]), lambda start: start <= lines.level)) AS band,
            len(list_filter(
                CAST(? AS DOUBLE[]), lambda start: start <= abs(game.home_score - game.away_score)
            )) AS margin_band,
            lines.seconds, lines.level
        FROM lines
        JOIN known_games AS game ON game.game_id = lines.game_id
        WHERE lines.level IS NOT NULL AND lines.started IS NOT NULL
    )
    SELECT
        started, band, margin_band, count(*) AS games, sum(seconds) AS seconds, {_EXACT_LEVELS} AS levels
    FROM banded
    WHERE band > 0
    GROUP BY ALL
    ORDER BY ALL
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
# The cutoff's Eastern date, as the leak check has the cutoff.
_CUTOFF_DAY = "CAST(timezone('America/New_York', getvariable('forget_after')) AS DATE)"
_RESULT_NOT_KNOWN = "game_date > getvariable('forget_results_after')"
_OF_A_LATER_GAME = f"game_id IN (SELECT game_id FROM core.games WHERE {_RESULT_NOT_KNOWN})"
_SEASON_NOT_OVER = (
    "make_date(season + 1, 7, 1) > getvariable('forget_results_after') OR season IN ("
    f"SELECT season FROM core.games WHERE season_type = 'regular' AND {_RESULT_NOT_KNOWN})"
)
# The columns that say where a row came from and when it was written. No view of the reader has them.
_WRITTEN = ("source", "source_file_id", "parser_version", "loaded_at")


@dataclass(frozen=True)
class Forget:
    """What one table holds that was learned after a cutoff, and how a scratch copy forgets it.

    ``gone`` picks the rows that weren't there yet, which are deleted. ``emptied`` picks the rows that
    were there with less in them: every column outside ``kept`` is emptied, so a column added to the
    table later is forgotten unless someone says it was known. ``put_back`` gives the columns that
    held something else before, each with what it held. ``worked_out`` gives the columns of those rows
    that are worked out from other rows and could hold something learned later. They are emptied too,
    and a row that loses only them isn't counted: it shows nothing was learned after the cutoff.
    """

    table: str
    about: str
    gone: str | None = None
    emptied: str | None = None
    kept: tuple[str, ...] = ()
    put_back: tuple[tuple[str, str], ...] = ()
    worked_out: tuple[str, ...] = ()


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
        "A team's row of such a game says who plays whom and where, and has no box score. Its stored "
        "rest and travel go too: the parser works them out skipping every game postponed since, so "
        "they can hold a postponement that wasn't known yet.",
        emptied=_OF_A_LATER_GAME,
        kept=("game_id", "team_id", "opponent_team_id", "is_home", *_WRITTEN),
        worked_out=("rest_days", "is_back_to_back", "travel_miles", "tz_shift_hours"),
    ),
    Forget("core.player_games", "No player has a line in such a game.", gone=_OF_A_LATER_GAME),
    Forget(
        "core.player_game_stats",
        "No player has a tracking or hustle number in such a game.",
        gone=_OF_A_LATER_GAME,
    ),
    Forget("core.stints", "No stint of such a game was played yet.", gone=_OF_A_LATER_GAME),
    Forget("core.possessions", "No possession of such a game was played yet.", gone=_OF_A_LATER_GAME),
    Forget("core.chances", "No chance of such a game was played yet.", gone=_OF_A_LATER_GAME),
    Forget("core.events", "No action of such a game had happened yet.", gone=_OF_A_LATER_GAME),
    Forget(
        "core.player_matchups",
        "Nobody had guarded anybody in such a game yet.",
        gone=_OF_A_LATER_GAME,
    ),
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
        "pregame.referee_assignments",
        "A version of the referee assignments posted after the cutoff wasn't posted yet, and nor was "
        "the crew of a later game that the box score gave.",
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
    Forget(
        "model.overrides",
        "An override entered after the cutoff wasn't entered yet, and one withdrawn after it was still "
        "in force.",
        gone=f"entered_at {_LEARNED_LATER}",
        emptied=f"withdrawn_at {_LEARNED_LATER}",
        kept=(
            "override_id",
            "game_id",
            "team_id",
            "player_id",
            "override_type",
            "value",
            "value_text",
            "reason",
            "entered_at",
            "expires_at",
            "source",
            "is_draft",
        ),
        put_back=(("is_active", "TRUE"),),
    ),
    Forget(
        "ref.coach_spells",
        "A coach whose spell began after the cutoff's Eastern date hadn't taken over yet, and one whose "
        "spell ended on or after it was still in charge.",
        gone=f"from_date > {_CUTOFF_DAY}",
        emptied=f"to_date >= {_CUTOFF_DAY}",
        kept=("team_id", "team", "coach", "from_date", "is_interim", "note", "checked_on"),
    ),
    Forget(
        "ref.player_seasons",
        "A season's totals weren't there before the season was over: before 1 July of its second year, "
        "or while one of its regular season games had no result.",
        gone=_SEASON_NOT_OVER,
    ),
)

# The tables a view of the reader may read that learn nothing as the days pass, each with the reason.
TIMELESS: dict[str, str] = {
    "ref.venues": "An arena, and where it stands.",
    "ref.players": "A player's birth date, his size and his draft, none of which a game changes.",
    "ref.teams": "A team's conference and division, which no game changes.",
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
    apart = (*put_back, *rule.kept, *rule.worked_out)
    emptied = [column for column in columns if column not in apart]
    changes = [f"{column} = {was}" for column, was in put_back.items()]
    changes += [f"{column} = NULL" for column in emptied]
    holds = [f"{column} IS DISTINCT FROM {was}" for column, was in put_back.items()]
    holds += [f"{column} IS NOT NULL" for column in emptied]
    return f"UPDATE {rule.table} SET {', '.join(changes)} WHERE ({rule.emptied}) AND ({' OR '.join(holds)})"


def empty_worked_out(rule: Forget) -> str:
    """Empty the worked-out columns of the picked rows."""
    changes = ", ".join(f"{column} = NULL" for column in rule.worked_out)
    return f"UPDATE {rule.table} SET {changes} WHERE ({rule.emptied})"


# E1 and E2: how long a team takes and how often it runs.

# The first chance of a possession that the clock didn't end: one the horn cut, or that ended in a
# heave, says nothing of how long a team takes. And a possession that began with the ball won in
# play, after a defensive rebound or a steal, which is one a team can run on.
A_FIRST_CHANCE = "(chance.seq = 1 AND chance.end_type <> 'period_end' AND NOT chance.is_heave)"
WON_IN_PLAY = "chance.start_type IN ('defensive_rebound', 'live_turnover')"

# E1 and E2. For each team in each game of some seasons before a day, the preseason's left out: the
# first chances of its possessions, as A_FIRST_CHANCE has them, the seconds they took between them,
# how many began with the ball won in play, and how many of those were in transition. Garbage time
# is in: a game's possessions are counted to its end. The parameters are the first and last season
# and the day.
FIRST_CHANCES_OF_GAMES = f"""
    SELECT
        chance.game_id, chance.offense_team_id,
        count(*),
        sum(chance.end_seconds - chance.start_seconds),
        count(*) FILTER ({WON_IN_PLAY}),
        count(*) FILTER ({IN_TRANSITION})
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_FIRST_CHANCE}
    GROUP BY chance.game_id, chance.offense_team_id
    ORDER BY chance.game_id, chance.offense_team_id
"""

# F8. The first chances of some seasons before a day, the preseason's left out, by who had the
# ball: the season, the team on offense and the team on defense, the five on offense from the
# lowest id up, how many first chances they had, as A_FIRST_CHANCE has them, and the seconds those
# took between them. Garbage time is in, as it is for pace, and a chance with other than five
# listed on offense is left out. The parameters are the first and last season and the day.
FIRST_CHANCES_BY_FIVES = f"""
    SELECT
        chance.season, chance.offense_team_id, chance.defense_team_id,
        list_sort(chance.offense_player_ids),
        count(*),
        sum(chance.end_seconds - chance.start_seconds)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_FIRST_CHANCE}
        AND len(chance.offense_player_ids) = 5
    GROUP BY ALL
    ORDER BY ALL
"""

# E3. The rebounded misses of some seasons before a day, the preseason's left out, by who was on
# the floor: the game, the team on offense, the five on offense and the five on defense, each from
# the lowest id up, how many misses were rebounded and how many of them went to the offense, to a
# player or to the team. A miss with other than five listed on a side is left out, with heaves and
# garbage time, as the rebounding shares leave them out. The parameters are the first and last
# season, the day, and the margin and the seconds of the garbage-time rule.
REBOUNDS_BY_FIVES = f"""
    SELECT
        chance.game_id, chance.offense_team_id,
        list_sort(chance.offense_player_ids), list_sort(chance.defense_player_ids),
        count(*),
        count(*) FILTER (chance.rebound_type IN ('offensive', 'team_offensive'))
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_REBOUND}
        AND len(chance.offense_player_ids) = 5
        AND len(chance.defense_player_ids) = 5
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# F5. Each player's height in inches, where one is on file.
HEIGHTS = """
    SELECT player.player_id, player.height_in
    FROM known_players AS player
    WHERE player.height_in IS NOT NULL
    ORDER BY player.player_id
"""

# E5. The chances of some seasons before a day, the preseason's left out, by who defended them: the
# game, the team with the ball, the five on defense from the lowest id up, how many chances they
# defended, how many of those were tries, how many of the tries drew a shooting foul charged to one
# of the five, and how many fouls not on a shot one of the five was charged with. Heaves and
# garbage time are left out, and a chance with other than five listed on defense. The parameters
# are the first and last season, the day, and the margin and the seconds of the garbage-time rule.
FOULS_BY_DEFENSE_FIVES = f"""
    WITH defended AS (
        SELECT
            chance.game_id, chance.offense_team_id, list_sort(chance.defense_player_ids) AS five,
            count(*) AS chances,
            count(*) FILTER ({A_TRY}) AS tries,
            count(*) FILTER (
                {A_TRY} AND {A_FOUL_CHARGED}
                AND list_contains(chance.defense_player_ids, chance.foul_player_id)
            ) AS shooting
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND len(chance.defense_player_ids) = 5
            AND {counted("$4", "$5")}
        GROUP BY ALL
    ),
    charged AS (
        SELECT
            foul.game_id, foul.offense_team_id, list_sort(foul.defense_player_ids) AS five,
            count(*) AS others
        FROM known_fouls AS foul
        WHERE foul.season BETWEEN $1 AND $2
            AND foul.season_type <> 'preseason'
            AND foul.game_date < $3
            AND {AN_OTHER_FOUL}
            AND list_contains(foul.defense_player_ids, foul.player_id)
            AND {fouls_counted("$4", "$5")}
        GROUP BY ALL
    )
    SELECT
        defended.game_id, defended.offense_team_id, defended.five, defended.chances, defended.tries,
        defended.shooting, coalesce(charged.others, 0)
    FROM defended
    LEFT JOIN charged
        ON charged.game_id = defended.game_id
        AND charged.offense_team_id = defended.offense_team_id
        AND charged.five = defended.five
    ORDER BY ALL
"""

# E5. Over the same chances, each player who defended one: how many chances the opponents had
# while he was on the floor, and how many fouls not on a shot he was charged with in them. The
# parameters are the same.
OTHER_FOUL_TOTALS_BY_PLAYER = f"""
    WITH defended AS (
        SELECT on_floor.player_id, count(*) AS chances
        FROM known_chances AS chance, unnest(chance.defense_player_ids) AS on_floor(player_id)
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {counted("$4", "$5")}
        GROUP BY on_floor.player_id
    ),
    charged AS (
        SELECT foul.player_id, count(*) AS fouls
        FROM known_fouls AS foul
        WHERE foul.season BETWEEN $1 AND $2
            AND foul.season_type <> 'preseason'
            AND foul.game_date < $3
            AND {AN_OTHER_FOUL}
            AND list_contains(foul.defense_player_ids, foul.player_id)
            AND {fouls_counted("$4", "$5")}
        GROUP BY foul.player_id
    )
    SELECT defended.player_id, defended.chances, coalesce(charged.fouls, 0)
    FROM defended
    LEFT JOIN charged ON charged.player_id = defended.player_id
    ORDER BY defended.player_id
"""

# G5. The crew of every game as it stood at the cutoff: the officials of the latest version known
# of each game, the alternate left out, and an official with no ID yet. One row for each game with
# its officials in order.
CREWS = """
    SELECT game_id, list(official_id ORDER BY official_id)
    FROM (
        SELECT game_id, official_id, role
        FROM known_referees
        QUALIFY known_at = max(known_at) OVER (PARTITION BY game_id)
    )
    WHERE role IS DISTINCT FROM 'alternate' AND official_id IS NOT NULL
    GROUP BY game_id
    ORDER BY game_id
"""

# G5. One game's crew at the cutoff, as CREWS has it: one row for each official, with whether he
# has an ID.
CREW_OF_GAME = """
    SELECT official_id
    FROM (
        SELECT official_id, role
        FROM known_referees
        WHERE game_id = ?
        QUALIFY known_at = max(known_at) OVER ()
    )
    WHERE role IS DISTINCT FROM 'alternate'
    ORDER BY official_id
"""

# H1 and H2. Every stint of the regulation of the games of some seasons before a day, the
# preseason's left out, with five on each side and a possession in it: the game, whether it was on a
# neutral floor, when the stint started in seconds from the tip, the home team's margin then, the two
# fives, and each team's possessions and points in it. Garbage time is left out, as the fits of
# player impact leave it out. The parameters are the first and last season, the day, the margin and
# the seconds of the garbage-time rule, and the seconds of regulation.
STATE_STINTS = """
    SELECT
        stints.game_id, games.is_neutral_site, stints.start_seconds, stints.start_margin,
        stints.home_player_ids, stints.away_player_ids, stints.home_possessions, stints.home_points,
        stints.away_possessions, stints.away_points
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.season BETWEEN $1 AND $2
        AND stints.season_type <> 'preseason'
        AND stints.game_date < $3
        AND len(stints.home_player_ids) = 5
        AND len(stints.away_player_ids) = 5
        AND stints.home_possessions + stints.away_possessions > 0
        AND NOT (abs(stints.start_margin) >= $4 AND stints.start_seconds > $5)
        AND stints.start_seconds < $6
    ORDER BY stints.game_date, stints.game_id, stints.seq
"""

# H1, garbage time. Every stint of the regulation of the same games, garbage time in, in the order
# they were played, to find where both benches were emptied: the game, whether it was on a neutral
# floor, when the stint started and ended in seconds from the tip, the home team's margin as it
# started, the two fives, each team's possessions and points in it, and the home team and the
# visitor. A stint with other than five on a side is in, for the step it covers. The parameters are
# the first and last season, the day, and the seconds of regulation.
EVERY_STINT = """
    SELECT
        stints.game_id, games.is_neutral_site, stints.start_seconds, stints.start_margin,
        stints.home_player_ids, stints.away_player_ids, stints.home_possessions, stints.home_points,
        stints.away_possessions, stints.away_points, stints.end_seconds, games.home_team_id,
        games.away_team_id
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.season BETWEEN $1 AND $2
        AND stints.season_type <> 'preseason'
        AND stints.game_date < $3
        AND stints.start_seconds < $4
    ORDER BY stints.game_date, stints.game_id, stints.seq
"""

# B14. Every player's line of the league's finished games of some seasons played before a day, the
# preseason's left out, in the order they were played: the game, the player, his seconds and his
# fouls. The parameters are the first and last season and the day.
EXIT_LINES = """
    SELECT line.game_id, line.player_id, line.seconds, line.pf
    FROM known_player_games AS line
    JOIN known_games AS games ON games.game_id = line.game_id
    WHERE line.season BETWEEN $1 AND $2
        AND line.season_type <> 'preseason'
        AND line.game_date < $3
        AND line.seconds > 0
    ORDER BY line.game_date, games.tip_at, line.game_id, line.player_id
"""

# H1. The league's field goals over the team box scores of some seasons before a day, the
# preseason's left out, and the possessions they came in: attempts, threes attempted, makes and
# threes made. A line without its counts is left out. The parameters are the first and last season
# and the day.
STATE_SHOOTING = """
    SELECT sum(fga), sum(fg3a), sum(fgm), sum(fg3m), sum(possessions)
    FROM known_team_games
    WHERE season BETWEEN $1 AND $2
        AND season_type <> 'preseason'
        AND game_date < $3
        AND fga IS NOT NULL
        AND fg3a IS NOT NULL
        AND fgm IS NOT NULL
        AND fg3m IS NOT NULL
        AND possessions > 0
"""

# G7. Each of a game's two teams' games of the season's play-in and playoffs before it whose results
# were known, and in the playoffs how many of those against tonight's opponent it won and lost: the
# series so far. The parameters are the season, the game's date and the two teams.
POSTSEASON_SO_FAR = """
    WITH sides AS (
        SELECT
            game_id, season, season_type, game_date, home_team_id AS team_id,
            away_team_id AS opponent_team_id, home_score > away_score AS won
        FROM known_games
        UNION ALL
        SELECT
            game_id, season, season_type, game_date, away_team_id AS team_id,
            home_team_id AS opponent_team_id, away_score > home_score AS won
        FROM known_games
    )
    SELECT
        team_id,
        count(*) AS games,
        count(*) FILTER (WHERE in_series AND won) AS wins,
        count(*) FILTER (WHERE in_series AND NOT won) AS losses
    FROM (
        SELECT *, season_type = 'playoffs' AND opponent_team_id IN ($3, $4) AS in_series
        FROM sides
    )
    WHERE season = $1
        AND season_type IN ('play_in', 'playoffs')
        AND game_date < $2
        AND team_id IN ($3, $4)
    GROUP BY team_id
"""

# G7. Whether a game is one of the NBA Cup's, from the schedule. The parameter is the game.
IS_CUP = """
    SELECT is_cup FROM known_schedule WHERE game_id = ?
"""

# G6. Every team's regular season of a season as of a day: its conference, the regular season games
# it has on the schedule that weren't postponed, and of them those before the day whose results were
# known and how many it won. With them is the day the season's regular season began. The parameters
# are the season and the day.
STANDINGS = """
    WITH scheduled AS (
        SELECT game_id, game_date, home_team_id AS team_id FROM known_schedule
        WHERE season = $1 AND season_type = 'regular' AND NOT is_postponed
        UNION ALL
        SELECT game_id, game_date, away_team_id AS team_id FROM known_schedule
        WHERE season = $1 AND season_type = 'regular' AND NOT is_postponed
    ),
    results AS (
        SELECT home_team_id AS team_id, home_score > away_score AS won FROM known_games
        WHERE season = $1 AND season_type = 'regular' AND game_date < $2
        UNION ALL
        SELECT away_team_id AS team_id, away_score > home_score AS won FROM known_games
        WHERE season = $1 AND season_type = 'regular' AND game_date < $2
    ),
    played AS (
        SELECT team_id, count(*) AS games, count(*) FILTER (WHERE won) AS wins
        FROM results
        GROUP BY team_id
    )
    SELECT
        scheduled.team_id, teams.conference, count(*) AS scheduled,
        coalesce(any_value(played.games), 0) AS played, coalesce(any_value(played.wins), 0) AS wins,
        (SELECT min(game_date) FROM scheduled) AS opened
    FROM scheduled
    JOIN known_teams AS teams ON teams.team_id = scheduled.team_id
    LEFT JOIN played ON played.team_id = scheduled.team_id
    GROUP BY scheduled.team_id, teams.conference
    ORDER BY scheduled.team_id
"""

# E9. The coach in charge of each of a game's two teams on its date, with the day his spell began,
# and the team's games of any kind but the preseason from that day to before the game whose results
# were known. The parameters are the game's date and the two teams.
COACH_TENURE = """
    SELECT
        spell.team_id, spell.coach, spell.from_date,
        (
            SELECT count(*)
            FROM known_games AS games
            WHERE games.season_type <> 'preseason'
                AND spell.team_id IN (games.home_team_id, games.away_team_id)
                AND games.game_date >= spell.from_date
                AND games.game_date < $1
        ) AS games
    FROM known_coaches AS spell
    WHERE spell.team_id IN ($2, $3)
        AND spell.from_date <= $1
        AND (spell.to_date IS NULL OR spell.to_date >= $1)
    ORDER BY spell.team_id, spell.from_date
"""

# B11. The seconds each player of a game's two teams played in each of the team's games of a season
# before a day whose results were known, the preseason's left out, newest first: the game, its kind,
# the team, the player and his seconds. A player who didn't play has none. The parameters are the
# season, the day and the two teams.
DEPTH_SECONDS = """
    SELECT line.game_id, line.season_type, line.team_id, line.player_id, line.seconds
    FROM known_player_games AS line
    WHERE line.season = $1
        AND line.season_type <> 'preseason'
        AND line.game_date < $2
        AND line.team_id IN ($3, $4)
        AND line.seconds > 0
    ORDER BY line.game_date DESC, line.game_id, line.team_id, line.player_id
"""


# Stage 3: the possession simulator's state. Each statement below reads the reader's views only.


# How a period ends, in seconds from the tip: four quarters of 12 minutes, then overtimes of 5.
def period_end(period: str) -> str:
    """The second from the tip at which the period ``period`` names ends."""
    return f"(CASE WHEN {period} <= 4 THEN 720 * {period} ELSE 2880 + 300 * ({period} - 4) END)"


# The seconds left in its period as a chance began, and as it ended.
LEFT_AT_START = f"({period_end('chance.period')} - chance.start_seconds)"
LEFT_AT_END = f"({period_end('chance.period')} - chance.end_seconds)"
# How long a chance took.
CHANCE_SECONDS = "(chance.end_seconds - chance.start_seconds)"
# The shot clock a chance began with: 14 seconds after an offensive rebound, and 24 otherwise. The
# feed has no shot clock, so this is the rule's and the chance's length stands in for it.
SHOT_CLOCK = "(CASE WHEN chance.start_type = 'offensive_rebound' THEN 14 ELSE 24 END)"
# A sum of seconds, kept exact: the feed's clock runs in tenths.
EXACT_SECONDS = "sum(CAST(chance.end_seconds - chance.start_seconds AS DECIMAL(18, 3)))"


def clock_band(early: str, late: str) -> str:
    """Which band of its shot clock a chance ended in: 0 early, before the share ``early`` of the
    clock had run, 2 late, from the share ``late`` on, and 1 between. The two are the statement's
    names for its parameters."""
    return f"""(CASE WHEN {CHANCE_SECONDS} < {early} * {SHOT_CLOCK} THEN 0
            WHEN {CHANCE_SECONDS} >= {late} * {SHOT_CLOCK} THEN 2 ELSE 1 END)"""


# What a stage 3 count of chances leaves out besides heaves and garbage time: a chance the horn
# ended, whose length and ending the clock chose.
NOT_AT_THE_HORN = "chance.end_type <> 'period_end'"
# A chance whose start type says how its clock began: the first of its possession, or one after an
# offensive rebound. A later chance of a possession that began after a dead ball, mostly one the
# offense kept the ball for after free throws, is in no count by start type: it is a dead ball by
# the builder's type, but not the first chance's dead ball, and not a second chance after a miss.
A_FRESH_START = "(chance.seq = 1 OR chance.start_type = 'offensive_rebound')"

# H6. Each team's chances in each game of some seasons before a day, the preseason's left out, by
# how they began: the game, the team with the ball, the start type, how many chances, the seconds
# they took between them, and how many ended within 8 seconds. A chance the horn cut or that ended
# in a heave is left out, and garbage time is in, as pace (E1) has them. A chance after an offensive
# rebound is counted from the rebound, and a later chance after a dead ball is left out, as
# A_FRESH_START has it. The parameters are the first and last season and the day.
CHANCES_BY_START = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.start_type,
        count(*),
        {EXACT_SECONDS},
        count(*) FILTER ({CHANCE_SECONDS} <= {TRANSITION_SECONDS})
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_FRESH_START}
        AND {NOT_AT_THE_HORN}
        AND NOT chance.is_heave
    GROUP BY ALL
    ORDER BY ALL
"""

# H6. The chances of some seasons before a day that a player ended, the preseason's, heaves,
# garbage time, those the horn ended and later chances after a dead ball left out, by the season,
# the player, the start type, the band of the shot clock they ended in and whether the chance was in
# transition: how many, and how many were turnovers. The parameters are the first and last season,
# the day, the margin and the seconds of the garbage-time rule, and the shares of the clock where its
# early band ends and its late band begins.
ENDINGS_BY_START = f"""
    SELECT
        chance.season, chance.player_id, chance.start_type, {clock_band("$6", "$7")} AS band,
        {IN_TRANSITION} AS in_transition,
        count(*),
        count(*) FILTER (chance.end_type = 'turnover')
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.player_id IS NOT NULL
        AND {ENDED_BY_SOMEBODY}
        AND {A_FRESH_START}
        AND {NOT_AT_THE_HORN}
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# H6 and E8. The field goal attempts of the same chances with a zone, by the season, the player,
# the start type, the band of the shot clock, whether the chance was in transition and the zone:
# how many, how many drew no foul and how many of those went in, how many went in and how many of
# those were assisted. The parameters are the same.
SHOTS_BY_START = f"""
    SELECT
        chance.season, chance.player_id, chance.start_type, {clock_band("$6", "$7")} AS band,
        {IN_TRANSITION} AS in_transition, chance.zone,
        count(*),
        count(*) FILTER (NOT chance.is_shooting_foul),
        count(*) FILTER (NOT chance.is_shooting_foul AND chance.is_made),
        count(*) FILTER (chance.is_made),
        count(*) FILTER (chance.is_made AND chance.assist_player_id IS NOT NULL)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.player_id IS NOT NULL
        AND {A_SHOT}
        AND {one_of("chance.zone", SHOT_ZONES)}
        AND {A_FRESH_START}
        AND {NOT_AT_THE_HORN}
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# H6. Every chance of the same games, whoever ended it or nobody, by the start type and the band of
# the shot clock: how many, and how many ended in a turnover charged to no player, a shot clock
# violation among them. The parameters are the same.
TEAM_TURNOVERS_BY_START = f"""
    SELECT
        chance.start_type, {clock_band("$6", "$7")} AS band,
        count(*),
        count(*) FILTER (chance.end_type = 'turnover' AND chance.player_id IS NULL)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_FRESH_START}
        AND {NOT_AT_THE_HORN}
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# E8. The field goal attempts with a zone of the chances after an offensive rebound of some seasons
# before a day, the preseason's, heaves, garbage time and those the horn ended left out (a later
# chance after a dead ball is no second chance: no miss came before it), by the
# season, the team with the ball, the team defending, the player and the zone: how many, how many
# drew no foul and how many of those went in. The parameters are the first and last season, the
# day, and the margin and the seconds of the garbage-time rule.
SECOND_CHANCE_SHOTS = f"""
    SELECT
        chance.season, chance.offense_team_id, chance.defense_team_id, chance.player_id, chance.zone,
        count(*),
        count(*) FILTER (NOT chance.is_shooting_foul),
        count(*) FILTER (NOT chance.is_shooting_foul AND chance.is_made)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.start_type = 'offensive_rebound'
        AND chance.player_id IS NOT NULL
        AND {A_SHOT}
        AND {one_of("chance.zone", SHOT_ZONES)}
        AND {NOT_AT_THE_HORN}
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# The seconds from the start of a chance to the start of the next one of its period, or to the horn where
# none began after it, in a statement that has every later chance of the period. It has the time a miss
# is in the air and the ball is brought in, which belongs to no chance.
SPENT = f"""(coalesce(
            lead(chance.start_seconds) OVER (
                PARTITION BY chance.game_id, chance.period
                ORDER BY chance.start_seconds, chance.possession_start_seconds, chance.chance_id
            ),
            {period_end("chance.period")}
        ) - chance.start_seconds)"""

# H7. The chances of some seasons before a day that began with fewer than some seconds left in
# their period, the preseason's left out, by the season, whether the period was the fourth or an
# overtime, the whole seconds left as the chance began and, in the fourth or an overtime, the margin
# of the team with the ball as its possession began, held to MOST_MARGIN either way, and whether the
# defense was charged with a foul not on a shot within some seconds of the chance's start (before the
# fourth, 0 and false): how many, how many the horn ended, how
# many ended in a heave and how many heaves went in, how many ended in another field goal attempt
# and how many of those went in, how many in a turnover and how many at the line, a heave in none of
# the last four, the seconds they took between them and the points they scored. Then, of those that
# ended in neither the horn nor a heave, how many took each twentieth of the seconds left, and last
# how many took all of them, by SPENT. Garbage time is in: a period ends however far apart the teams
# are. The parameters are the first and last season, the day, the seconds left and the seconds within
# which a foul is quick.
MOST_MARGIN = 20
USED_PARTS = 20
_USED = f"least(floor({USED_PARTS} * chance.spent / chance.left_at_start + 1e-9), {USED_PARTS})"
_IN_PLAY = "chance.end_type <> 'period_end' AND NOT chance.is_heave AND chance.left_at_start > 0"
_USED_COUNTS = ",\n        ".join(
    f"count(*) FILTER ({_IN_PLAY} AND {_USED} = {part})" for part in range(USED_PARTS + 1)
)
PERIOD_ENDINGS = f"""
    WITH late AS (
        SELECT chance.*, {LEFT_AT_START} AS left_at_start, {SPENT} AS spent
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND {LEFT_AT_START} < $4
            AND {LEFT_AT_START} >= 0
    ),
    quick AS (
        SELECT DISTINCT chance.chance_id
        FROM late AS chance, unnest(chance.other_foul_actions) AS listed(action_number)
        JOIN known_fouls AS foul
            ON foul.game_id = chance.game_id AND foul.action_number = listed.action_number
        WHERE chance.period >= 4
            AND foul.team_id = chance.defense_team_id
            AND {AN_OTHER_FOUL}
            AND foul.elapsed_seconds - chance.start_seconds <= $5
    )
    SELECT
        chance.season, chance.period >= 4 AS is_last, floor(chance.left_at_start)::INTEGER AS whole_left,
        CASE WHEN chance.period >= 4
            THEN greatest(least(chance.start_margin, {MOST_MARGIN}), -{MOST_MARGIN}) ELSE 0 END AS margin,
        quick.chance_id IS NOT NULL AS is_quick,
        count(*),
        count(*) FILTER (chance.end_type = 'period_end'),
        count(*) FILTER (chance.is_heave),
        count(*) FILTER (chance.is_heave AND chance.end_type = 'made_fg'),
        count(*) FILTER (NOT chance.is_heave AND {A_SHOT}),
        count(*) FILTER (NOT chance.is_heave AND chance.end_type = 'made_fg'),
        count(*) FILTER (NOT chance.is_heave AND chance.end_type = 'turnover'),
        count(*) FILTER (NOT chance.is_heave AND chance.end_type = 'free_throws'),
        {EXACT_SECONDS},
        sum(CASE WHEN chance.end_type = 'made_fg' THEN chance.shot_value ELSE 0 END + chance.ftm),
        {_USED_COUNTS}
    FROM late AS chance
    LEFT JOIN quick ON quick.chance_id = chance.chance_id
    GROUP BY ALL
    ORDER BY ALL
"""

# H3. The fouls that count toward the penalty: every personal foul but an offensive one and a
# double foul, as in swish.parsers.game_state.
_NOT_TEAM_FOULS = ("double_personal", "offensive", "charge", "offensive_off_the_ball")
TEAM_FOULS = tuple(kind for kind in PERSONAL_FOULS if kind not in _NOT_TEAM_FOULS)
# A team is in the penalty once it has this many such fouls in a quarter, or in an overtime, or
# this many in the last two minutes of a period.
QUARTER_FOULS = 4
OVERTIME_FOULS = 3
LATE_SECONDS = 120
LATE_FOULS = 1


def with_standings(chances: str, fouls: str, columns: str = "") -> str:
    """The common tables that give each of some chances the defense's standing toward the penalty as it
    began. ``chances`` has them, ``before`` how many fouls toward the penalty the defense had in the
    period by then and how many of those in its last two minutes, and ``during`` the fouls not on a
    shot it was charged with in the chance and the seconds from the chance's start to the first.

    A foul at the second a chance began is before it, unless it is one of the chance's own: a foul
    not on a shot it lists, or the shooting foul it ended in, by its fouler at the second it ended (a
    chance with no fouler on file has none to leave out). ``chances`` and ``fouls`` are the
    conditions on the rows ``chance`` and ``foul`` that are read, and ``columns`` what else of a
    chance to keep, each with a comma before it."""
    return f"""chances AS (
        SELECT
            chance.chance_id, chance.game_id, chance.period, chance.defense_team_id,
            chance.start_seconds, chance.end_seconds, chance.other_foul_actions, chance.end_type,
            chance.is_shooting_foul, chance.foul_player_id, chance.fta, chance.seq,
            chance.is_defense_in_bonus, {LEFT_AT_START} AS left_at_start{columns}
        FROM known_chances AS chance
        WHERE {chances}
    ),
    team_fouls AS (
        SELECT
            foul.game_id, foul.period, foul.team_id, foul.player_id, foul.action_number,
            foul.elapsed_seconds, {period_end("foul.period")} - foul.elapsed_seconds AS left_at_foul
        FROM known_fouls AS foul
        WHERE {fouls}
            AND {one_of("foul.sub_type", TEAM_FOULS)}
    ),
    before AS (
        SELECT
            chances.chance_id,
            count(team_fouls.action_number) AS fouls,
            count(team_fouls.action_number) FILTER (team_fouls.left_at_foul <= {LATE_SECONDS}) AS late
        FROM chances
        LEFT JOIN team_fouls
            ON team_fouls.game_id = chances.game_id
            AND team_fouls.period = chances.period
            AND team_fouls.team_id = chances.defense_team_id
            AND (
                team_fouls.elapsed_seconds < chances.start_seconds
                OR (
                    team_fouls.elapsed_seconds = chances.start_seconds
                    AND NOT list_contains(chances.other_foul_actions, team_fouls.action_number)
                    AND NOT (
                        chances.foul_player_id IS NOT NULL
                        AND chances.is_shooting_foul
                        AND team_fouls.elapsed_seconds = chances.end_seconds
                        AND team_fouls.player_id = chances.foul_player_id
                    )
                )
            )
        GROUP BY chances.chance_id
    ),
    during AS (
        SELECT
            chances.chance_id, count(*) AS fouls,
            min(foul.elapsed_seconds - chances.start_seconds) AS first_after
        FROM chances, unnest(chances.other_foul_actions) AS listed(action_number)
        JOIN known_fouls AS foul
            ON foul.game_id = chances.game_id AND foul.action_number = listed.action_number
        WHERE foul.team_id = chances.defense_team_id AND {AN_OTHER_FOUL}
        GROUP BY chances.chance_id
    )"""


# H3. The chances of some seasons before a day, the preseason's, heaves and garbage time left out,
# by the defense's standing toward the penalty as each began: whether the period was an overtime,
# whether two minutes or fewer were left in it, whether it was one of the first three quarters, how
# many fouls toward the penalty the defense had
# in the period before the chance, and how many of them in its last two minutes, with whether the
# possession builder had the defense in the penalty as the possession began, for a chance that
# began it. For each: how many chances, how many fouls not on a shot the defense was charged with
# during them, how many ended at the line with no shooting foul, and the free throws those gave. The
# parameters are the first and last season, the day, and the margin and the seconds of the
# garbage-time rule.
_NOT_PRESEASON_BEFORE = (
    "{0}.season BETWEEN $1 AND $2 AND {0}.season_type <> 'preseason' AND {0}.game_date < $3"
)
PENALTY_CHANCES = f"""
    WITH {
    with_standings(
        f"{_NOT_PRESEASON_BEFORE.format('chance')} AND {counted('$4', '$5')}",
        _NOT_PRESEASON_BEFORE.format("foul"),
    )
}
    SELECT
        chances.period > 4 AS is_overtime,
        chances.left_at_start <= {LATE_SECONDS} AS is_late,
        chances.period < 4 AS is_early,
        before.fouls,
        before.late,
        CASE WHEN chances.seq = 1 THEN chances.is_defense_in_bonus END AS said_in_bonus,
        count(*),
        sum(coalesce(during.fouls, 0)),
        count(*) FILTER (chances.end_type = 'free_throws' AND NOT chances.is_shooting_foul),
        sum(chances.fta) FILTER (chances.end_type = 'free_throws' AND NOT chances.is_shooting_foul)
    FROM chances
    JOIN before ON before.chance_id = chances.chance_id
    LEFT JOIN during ON during.chance_id = chances.chance_id
    GROUP BY ALL
    ORDER BY ALL
"""

# H3. The same chances with five listed on defense, by the clock: the period, with every overtime as the
# fifth, which stretch of ``STRETCH_SECONDS`` of it the chance began in (an overtime is one stretch),
# whether that was in its last two minutes, the defense's fouls toward the penalty before the chance and
# those of them in the last two minutes, and the five. For each: how many chances, how many tries and how
# many of those drew a shooting foul by one of the five, and how many fouls not on a shot the defense was
# charged with. The parameters are the same.
STRETCH_SECONDS = 240
FOULS_BY_CLOCK = f"""
    WITH {
    with_standings(
        f"{_NOT_PRESEASON_BEFORE.format('chance')} AND len(chance.defense_player_ids) = 5 "
        f"AND {counted('$4', '$5')}",
        _NOT_PRESEASON_BEFORE.format("foul"),
        f''', list_sort(chance.defense_player_ids) AS five, {A_TRY} AS is_try,
            {A_FOUL_CHARGED} AND list_contains(chance.defense_player_ids, chance.foul_player_id)
                AS is_fouled''',
    )
}
    SELECT
        least(chances.period, 5) AS period,
        CASE WHEN chances.period > 4 THEN 0
            ELSE CAST(least(greatest(floor((720 - chances.left_at_start) / {STRETCH_SECONDS}), 0), 2)
                AS INTEGER) END AS stretch,
        chances.left_at_start <= {LATE_SECONDS} AS is_late,
        before.fouls, before.late, chances.five,
        count(*),
        count(*) FILTER (chances.is_try),
        count(*) FILTER (chances.is_try AND chances.is_fouled),
        sum(coalesce(during.fouls, 0))
    FROM chances
    JOIN before ON before.chance_id = chances.chance_id
    LEFT JOIN during ON during.chance_id = chances.chance_id
    GROUP BY ALL
    ORDER BY ALL
"""

# E7. The chances of the last minutes of the fourth quarter and of overtime of some seasons before
# a day, the preseason's left out, one row each in the order they were played: the season, the
# game's date, the team with the ball and the team defending, the margin of the team with the ball
# as its possession began, the seconds left as the chance began, its place in its possession and
# how it began, the seconds it took, how it ended, whether it ended in a heave, whether it ended at
# the line with no shooting foul, how many fouls not on a shot the defense was charged with during
# it, and the seconds from its start to the first of those, null with none. Garbage time is
# left out, by the design's rule: in the last minutes it is a margin of 20 or more, where the
# benches are in and pace is the game state's (H1). The parameters are the first and last season,
# the day, the seconds left from which a chance counts, and the margin and the seconds of the
# garbage-time rule.
LATE_CHANCES = f"""
    WITH late AS (
        SELECT chance.*
        FROM known_chances AS chance
        WHERE chance.season BETWEEN $1 AND $2
            AND chance.season_type <> 'preseason'
            AND chance.game_date < $3
            AND chance.period >= 4
            AND {LEFT_AT_START} <= $4
            AND {LEFT_AT_START} >= 0
            AND NOT (abs(chance.start_margin) >= $5 AND chance.possession_start_seconds > $6)
    ),
    during AS (
        SELECT
            chance.chance_id, count(*) AS fouls,
            min(foul.elapsed_seconds - chance.start_seconds) AS first_after
        FROM late AS chance, unnest(chance.other_foul_actions) AS listed(action_number)
        JOIN known_fouls AS foul
            ON foul.game_id = chance.game_id AND foul.action_number = listed.action_number
        WHERE foul.team_id = chance.defense_team_id AND {AN_OTHER_FOUL}
        GROUP BY chance.chance_id
    )
    SELECT
        chance.season, chance.game_date, chance.offense_team_id, chance.defense_team_id,
        chance.start_margin, {LEFT_AT_START}, chance.seq, chance.start_type, {CHANCE_SECONDS},
        chance.end_type, chance.is_heave,
        chance.end_type = 'free_throws' AND NOT coalesce(chance.is_shooting_foul, false),
        coalesce(during.fouls, 0), during.first_after
    FROM late AS chance
    LEFT JOIN during ON during.chance_id = chance.chance_id
    ORDER BY chance.game_date, chance.game_id, chance.start_seconds, chance.seq
"""

# E7. The first chances of possessions that began with some seconds left in the first three
# quarters of the games of some seasons before a day, the preseason's left out, one row each: the
# season, the game's date, the team with the ball, how the possession began, the seconds left as it
# began and as its first chance ended, and how that chance ended. The parameters are the first and
# last season, the day, and the fewest and the most seconds left.
TWO_FOR_ONE_CHANCES = f"""
    SELECT
        chance.season, chance.game_date, chance.offense_team_id, chance.start_type, {LEFT_AT_START},
        {LEFT_AT_END}, chance.end_type
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.seq = 1
        AND chance.period <= 3
        AND {LEFT_AT_START} >= $4
        AND {LEFT_AT_START} < $5
        AND NOT chance.is_heave
    ORDER BY chance.game_date, chance.game_id, chance.start_seconds
"""

# E7. How long the first chances of the same games took, by the season and how the possession began: the
# tenths of a second the chance took, and how many took them. Outside a period's last minute the feed's
# clock is in whole seconds, so a length is counted as it is and never moved to the middle of its
# second. A chance that began within a shot clock of the end of its period is left out, and so, by
# A_FIRST_CHANCE, are one the horn cut and one that ended in a heave. Garbage time is in: these are the
# lengths the simulator draws a chance from, which every pace of the table is a multiple of. The
# parameters are the first and last season, the day and the seconds of the shot clock.
FIRST_CHANCE_LENGTHS = f"""
    SELECT chance.season, chance.start_type, round(10 * {CHANCE_SECONDS})::INTEGER, count(*)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_FIRST_CHANCE}
        AND {LEFT_AT_START} > $4
    GROUP BY ALL
    ORDER BY ALL
"""

# E7. The same chances of the first three quarters, and of the fourth before its last minutes with
# garbage time left out, by the season, the quarter, the margin of the team with the ball as its
# possession began, held to some points either way (0 before the fourth), and how the possession began:
# how many, and the seconds they took between them. The parameters are the first and last season, the
# day, the seconds of the shot clock, the seconds left where the fourth's last minutes begin, the
# margin and the seconds of the garbage-time rule, and the most points a margin is held to.
QUARTER_LENGTHS = f"""
    SELECT
        chance.season, chance.period,
        CASE WHEN chance.period = 4 THEN greatest(least(chance.start_margin, $8), -$8) ELSE 0 END AS margin,
        chance.start_type, count(*), {EXACT_SECONDS}
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND {A_FIRST_CHANCE}
        AND {LEFT_AT_START} > $4
        AND (
            chance.period <= 3
            OR (
                chance.period = 4
                AND {LEFT_AT_START} > $5
                AND NOT (abs(chance.start_margin) >= $6 AND chance.possession_start_seconds > $7)
            )
        )
    GROUP BY ALL
    ORDER BY ALL
"""

# D8. The matchups of some seasons before a day, the preseason's left out, by the season, the
# defender and the player on offense: the possessions and the seconds he guarded him, each summed
# exactly. A row whose numbers the box score didn't give is left out. The parameters are the first
# and last season and the day.
MATCHUP_TOTALS = """
    SELECT
        matchup.season, matchup.def_player_id, matchup.off_player_id,
        sum(CAST(matchup.partial_possessions AS DECIMAL(18, 3))),
        sum(CAST(matchup.matchup_seconds AS DECIMAL(18, 3))),
        count(DISTINCT matchup.game_id)
    FROM known_matchups AS matchup
    WHERE matchup.season BETWEEN $1 AND $2
        AND matchup.season_type <> 'preseason'
        AND matchup.game_date < $3
        AND matchup.partial_possessions IS NOT NULL
    GROUP BY ALL
    ORDER BY ALL
"""

# D8. For each player on the rosters of a game and each of his games of the game's season and the
# one before whose result was known, the preseason's left out, oldest first: the game, its season,
# and the possessions he guarded anybody in it, summed exactly. A game the matchup box score lacks
# isn't counted. The parameter is the game.
GUARDED_BY_ROSTERS = """
    WITH tonight AS (
        SELECT game.season, roster.team_id, roster.player_id
        FROM known_schedule AS game
        JOIN known_rosters AS roster
            ON roster.team_id = game.home_team_id OR roster.team_id = game.away_team_id
        WHERE game.game_id = $1
    )
    SELECT
        tonight.team_id, tonight.player_id, matchup.game_id, matchup.season,
        sum(CAST(matchup.partial_possessions AS DECIMAL(18, 3)))
    FROM tonight
    JOIN known_matchups AS matchup
        ON matchup.def_player_id = tonight.player_id
        AND matchup.season BETWEEN tonight.season - 1 AND tonight.season
        AND matchup.season_type <> 'preseason'
        AND matchup.partial_possessions IS NOT NULL
    GROUP BY ALL
    ORDER BY tonight.team_id, tonight.player_id, min(matchup.game_date), matchup.game_id
"""

# F6. For each player on offense in each game of some seasons before a day, the preseason's left
# out: the possessions he was guarded by a defender whose height is on file, and the sum of those
# possessions times the defender's height, both summed exactly. The parameters are the first and
# last season and the day.
GUARDED_HEIGHTS = """
    SELECT
        matchup.season, matchup.game_id, matchup.off_player_id,
        sum(CAST(matchup.partial_possessions AS DECIMAL(18, 3))),
        sum(CAST(matchup.partial_possessions AS DECIMAL(18, 3)) * player.height_in)
    FROM known_matchups AS matchup
    JOIN known_players AS player ON player.player_id = matchup.def_player_id
    WHERE matchup.season BETWEEN $1 AND $2
        AND matchup.season_type <> 'preseason'
        AND matchup.game_date < $3
        AND matchup.partial_possessions IS NOT NULL
        AND player.height_in IS NOT NULL
    GROUP BY ALL
    ORDER BY ALL
"""

# F6. The field goal attempts with a zone of some seasons before a day, by the season, the game and
# the player: how many, how many were threes, how many twos and how many of those at the rim, and
# at the rim and elsewhere how many drew no foul and how many of those went in. The preseason's,
# heaves and garbage time are left out. The parameters are the first and last season, the day, and
# the margin and the seconds of the garbage-time rule.
SHOTS_BY_PLAYER_GAME = f"""
    SELECT
        chance.season, chance.game_id, chance.player_id,
        count(*),
        count(*) FILTER (chance.shot_value = 3),
        count(*) FILTER (chance.shot_value = 2),
        count(*) FILTER (chance.zone = '{RIM}'),
        count(*) FILTER (chance.zone = '{RIM}' AND NOT chance.is_shooting_foul),
        count(*) FILTER (chance.zone = '{RIM}' AND NOT chance.is_shooting_foul AND chance.is_made),
        count(*) FILTER (chance.zone <> '{RIM}' AND NOT chance.is_shooting_foul),
        count(*) FILTER (chance.zone <> '{RIM}' AND NOT chance.is_shooting_foul AND chance.is_made)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND chance.player_id IS NOT NULL
        AND {A_SHOT}
        AND {one_of("chance.zone", SHOT_ZONES)}
        AND {counted("$4", "$5")}
    GROUP BY ALL
    ORDER BY ALL
"""

# F7. The stints of a game's two teams in their games of the game's season whose results were
# known, the preseason's left out: the team, the five it had on the floor, and the possessions of
# both teams in the stint. The parameter is the game.
STINTS_OF_THE_TEAMS = """
    WITH tonight AS (
        SELECT game.season, game.home_team_id, game.away_team_id
        FROM known_schedule AS game
        WHERE game.game_id = $1
    ),
    sides AS (
        SELECT games.game_id, games.home_team_id AS team_id, TRUE AS is_home
        FROM known_games AS games, tonight
        WHERE games.season = tonight.season
            AND games.season_type <> 'preseason'
            AND games.home_team_id IN (tonight.home_team_id, tonight.away_team_id)
        UNION ALL
        SELECT games.game_id, games.away_team_id AS team_id, FALSE AS is_home
        FROM known_games AS games, tonight
        WHERE games.season = tonight.season
            AND games.season_type <> 'preseason'
            AND games.away_team_id IN (tonight.home_team_id, tonight.away_team_id)
    )
    SELECT
        sides.team_id,
        list_sort(CASE WHEN sides.is_home THEN stints.home_player_ids ELSE stints.away_player_ids END),
        stints.home_possessions + stints.away_possessions
    FROM sides
    JOIN known_stints AS stints ON stints.game_id = sides.game_id
    WHERE stints.home_possessions + stints.away_possessions > 0
    ORDER BY sides.team_id, stints.game_id, stints.seq
"""

# F7. How long each five had played together before each game it was on the floor in, over the games of
# some seasons before a day, the preseason's left out: the game, the five from the lowest id up, the
# possessions of both teams it had been on the floor for in its team's games of the season on earlier
# dates, and the same for each of its ten pairs, in the order of their ids. A stint with other than five
# on a side has no five. The parameters are the first and last season and the day.
TOGETHER_BEFORE = """
    WITH games AS (
        SELECT game_id, season, game_date, home_team_id, away_team_id
        FROM known_games
        WHERE season BETWEEN $1 AND $2
            AND season_type <> 'preseason'
            AND game_date < $3
    ),
    sides AS (
        SELECT games.*, games.home_team_id AS team_id, list_sort(stints.home_player_ids) AS five,
            stints.home_possessions + stints.away_possessions AS possessions
        FROM games
        JOIN known_stints AS stints ON stints.game_id = games.game_id
        UNION ALL
        SELECT games.*, games.away_team_id AS team_id, list_sort(stints.away_player_ids) AS five,
            stints.home_possessions + stints.away_possessions AS possessions
        FROM games
        JOIN known_stints AS stints ON stints.game_id = games.game_id
    ),
    fives AS (
        SELECT season, team_id, game_date, game_id, five, sum(possessions) AS played
        FROM sides
        WHERE len(list_distinct(five)) = 5 AND len(five) = 5
        GROUP BY ALL
    ),
    pairs AS (
        SELECT
            fives.season, fives.team_id, fives.game_date, fives.game_id,
            one.player_id AS first_id, other.player_id AS second_id, sum(fives.played) AS played
        FROM fives, unnest(fives.five) AS one(player_id), unnest(fives.five) AS other(player_id)
        WHERE one.player_id < other.player_id
        GROUP BY ALL
    ),
    fives_before AS (
        SELECT
            game_id, team_id, five,
            coalesce(sum(played) OVER (
                PARTITION BY season, team_id, five ORDER BY game_date
                RANGE BETWEEN UNBOUNDED PRECEDING AND INTERVAL 1 DAY PRECEDING
            ), 0) AS before
        FROM fives
    ),
    pairs_before AS (
        SELECT
            game_id, team_id, first_id, second_id,
            coalesce(sum(played) OVER (
                PARTITION BY season, team_id, first_id, second_id ORDER BY game_date
                RANGE BETWEEN UNBOUNDED PRECEDING AND INTERVAL 1 DAY PRECEDING
            ), 0) AS before
        FROM pairs
    )
    SELECT
        fives_before.game_id, fives_before.five, CAST(any_value(fives_before.before) AS BIGINT),
        list(CAST(pairs_before.before AS BIGINT) ORDER BY pairs_before.first_id, pairs_before.second_id)
    FROM fives_before
    JOIN pairs_before
        ON pairs_before.game_id = fives_before.game_id
        AND pairs_before.team_id = fives_before.team_id
        AND list_contains(fives_before.five, pairs_before.first_id)
        AND list_contains(fives_before.five, pairs_before.second_id)
    GROUP BY fives_before.game_id, fives_before.team_id, fives_before.five
    ORDER BY fives_before.game_id, fives_before.five
"""
