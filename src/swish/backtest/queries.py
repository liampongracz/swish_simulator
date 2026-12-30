"""Every SQL statement the backtest runs.

There are two kinds. The statements of the naive references are run through the feature builder's
reader, so they name its views and nothing else: a reference is a projection like any other, and
reads only what was known at the cutoff. The harness's own statements name tables, because the games
to walk and what happened in them are the harness's to know.

Fractions are kept out of the statements, as in the feature builder: each returns whole counts, which
come out the same whatever order DuckDB's threads finish in, and the Python that reads them divides.
"""

from collections.abc import Sequence

from swish.features.queries import (
    A_FIRST_CHANCE,
    A_FRESH_START,
    A_REBOUND,
    A_SHOT,
    A_TRY,
    AN_OFFENSIVE_FOUL,
    AN_OTHER_FOUL,
    CHANCE_SECONDS,
    ENDED_BY_SOMEBODY,
    IN_TRANSITION,
    LEFT_AT_START,
    NOT_AT_THE_HORN,
    RIM,
    SHOT_ZONES,
    SPENT,
    WON_IN_PLAY,
    clean_by_zone,
    counted,
    fouls_counted,
    one_of,
    was_available,
    with_standings,
)

# The harness.

# The finished games of a stretch of dates, in the order they were played.
GAMES_TO_WALK = """
    SELECT game_date, game_id, tip_at, season
    FROM core.games
    WHERE game_date BETWEEN ? AND ?
      AND status = 'final'
      AND season_type IN (SELECT unnest(?))
    ORDER BY game_date, tip_at, game_id
"""

# The games stage 2's simulated games are set against: the finished regular season games of a stretch
# of dates with their play-by-play loaded, so that each has its stints and its possessions.
SIMULATED_GAMES = """
    SELECT game_date, game_id, tip_at, season
    FROM core.games
    WHERE game_date BETWEEN ? AND ?
      AND status = 'final'
      AND season_type = 'regular'
      AND load_status = 'full'
      AND tip_at IS NOT NULL
    ORDER BY game_date, tip_at, game_id
"""

# What each player who played did, in the games named.
PLAYER_RESULTS = """
    SELECT game_id, team_id, player_id, seconds, points, oreb + dreb, ast, fg3m, stl, blk, tov
    FROM core.player_games
    WHERE game_id IN (SELECT unnest(?)) AND seconds > 0
    ORDER BY game_id, team_id, player_id
"""

# Each team's points by period in the games named, for the fourth quarters. A game whose sources had
# none is left out.
PERIOD_POINTS = """
    SELECT lines.game_id, lines.team_id = games.home_team_id, lines.period_points
    FROM core.team_games AS lines
    JOIN core.games AS games ON games.game_id = lines.game_id
    WHERE lines.game_id IN (SELECT unnest(?)) AND lines.period_points IS NOT NULL
    ORDER BY lines.game_id, lines.team_id
"""

# Every finished regular season game each player played in the seasons named, by date, with his
# points, rebounds, assists, steals and blocks: what the gate's reference for double-doubles and
# triple-doubles learns from, every game before the day and not only those walked.
SEASONS_PLAYED = """
    SELECT game.game_date, game.season, line.player_id, line.points, line.oreb + line.dreb, line.ast,
        line.stl, line.blk
    FROM core.player_games AS line
    JOIN core.games AS game ON game.game_id = line.game_id
    WHERE game.season IN (SELECT unnest(?))
      AND game.status = 'final'
      AND game.season_type = 'regular'
      AND line.seconds > 0
    ORDER BY game.game_date, line.game_id, line.player_id
"""

# How many of each team's players fouled out of each game named.
FOULED_OUT = """
    SELECT game_id, team_id, count(*) FILTER (WHERE pf >= 6)
    FROM core.player_games
    WHERE game_id IN (SELECT unnest(?))
    GROUP BY game_id, team_id
"""

# Whether each player on either team's list in the box score of each game named was available: he
# played or sat by the coach's decision, as the feature builder counts it.
WHO_WAS_AVAILABLE = f"""
    SELECT line.game_id, line.team_id, line.player_id, {was_available("line")}
    FROM core.player_games AS line
    WHERE line.game_id IN (SELECT unnest(?))
    ORDER BY line.game_id, line.team_id, line.player_id
"""

# Whether each player on a team's list in the box score of the games named started the game.
WHO_STARTED = """
    SELECT
        line.game_id, line.team_id, line.player_id,
        coalesce(line.is_starter, FALSE) AND coalesce(line.seconds, 0) > 0
    FROM core.player_games AS line
    WHERE line.game_id IN (SELECT unnest(?))
    ORDER BY line.game_id, line.team_id, line.player_id
"""

# Whether each player who was available in the games named entered the game. One who wasn't available
# has no row.
WHO_ENTERED = f"""
    SELECT line.game_id, line.team_id, line.player_id, coalesce(line.seconds, 0) > 0
    FROM core.player_games AS line
    WHERE line.game_id IN (SELECT unnest(?)) AND {was_available("line")}
    ORDER BY line.game_id, line.team_id, line.player_id
"""

# The final score of each game named. Overtime is in it, as the markets settle.
GAME_RESULTS = """
    SELECT game_id, home_score, away_score
    FROM core.games
    WHERE game_id IN (SELECT unnest(?)) AND status = 'final' AND home_score IS NOT NULL
    ORDER BY game_id
"""

# The closing spread and total of each game named, as each book had it: for each line, the number of
# books that posted it. A spread is read from the home team's side and a total from the over's. A close
# taken more than 10 minutes before the start is left out, since the line moved after it.
CLOSING_GAME_LINES = """
    SELECT snapshots.game_id, odds.market_key, odds.line, count(DISTINCT odds.book_key) AS books
    FROM market.odds_snapshots AS snapshots
    JOIN market.odds AS odds ON odds.snapshot_id = snapshots.snapshot_id
    WHERE snapshots.game_id IN (SELECT unnest(?))
        AND snapshots.snapshot_label = 'closing'
        AND snapshots.market_set = 'game_lines'
        AND NOT snapshots.is_late_close
        AND odds.line IS NOT NULL
        AND (
            (odds.market_key = 'spreads' AND odds.outcome = 'home')
            OR (odds.market_key = 'totals' AND odds.outcome = 'over')
        )
    GROUP BY snapshots.game_id, odds.market_key, odds.line
    ORDER BY snapshots.game_id, odds.market_key, odds.line
"""

# Every finished regular season game from one date to another, by date, with its season.
FINISHED_GAMES = """
    SELECT game_date, game_id, season
    FROM core.games
    WHERE game_date BETWEEN ? AND ?
      AND status = 'final'
      AND season_type = 'regular'
      AND home_score IS NOT NULL
    ORDER BY game_date, game_id
"""

# The closing snapshot of game lines of each of those games, taken within 10 minutes of the start,
# with the time it was taken and what happened: the home margin and the total.
CLOSING_GAME_SNAPSHOTS = """
    SELECT game.game_date, game.game_id, game.season, snapshots.snapshot_id, snapshots.snapshot_at,
        game.home_score - game.away_score, game.home_score + game.away_score
    FROM core.games AS game
    JOIN market.odds_snapshots AS snapshots ON snapshots.game_id = game.game_id
    WHERE game.game_date BETWEEN ? AND ?
      AND game.status = 'final'
      AND game.season_type = 'regular'
      AND game.home_score IS NOT NULL
      AND snapshots.snapshot_label = 'closing'
      AND snapshots.market_set = 'game_lines'
      AND NOT snapshots.is_late_close
    QUALIFY snapshots.snapshot_at = max(snapshots.snapshot_at) OVER (PARTITION BY game.game_id)
    ORDER BY game.game_date, game.game_id, snapshots.snapshot_id
"""

# The market's view of each game named at the close, as the pricer read it into market.consensus:
# for each game line and standard prop, the first side (home, over or yes) at the market's line,
# with the market's chance of it both ways the vig is taken off. A one-sided market is left out, as
# its chance still has the vig in, and so is a close taken more than 10 minutes before the start.
# A close pulled in several calls is several closing snapshots made for one time, and every one of
# them is read; where a game has closes of a market set made for different times, the newest.
CLOSING_CONSENSUS = """
    SELECT snapshots.game_id, consensus.snapshot_id, consensus.market_key, consensus.player_id,
        consensus.outcome, consensus.line, consensus.market_prob, consensus.market_prob_power,
        consensus.n_books, consensus.avg_vig, consensus.is_thin, consensus.is_one_sided
    FROM market.odds_snapshots AS snapshots
    JOIN market.consensus AS consensus ON consensus.snapshot_id = snapshots.snapshot_id
    JOIN market.markets AS markets ON markets.market_key = consensus.market_key
    WHERE snapshots.game_id IN (SELECT unnest(?))
        AND snapshots.snapshot_label = 'closing'
        AND NOT snapshots.is_late_close
        AND markets.collect_group IN ('game_lines', 'props_standard')
        AND consensus.outcome IN ('home', 'over', 'yes')
        AND NOT consensus.is_one_sided
    QUALIFY coalesce(snapshots.slot_at, snapshots.snapshot_at)
        = max(coalesce(snapshots.slot_at, snapshots.snapshot_at)) OVER (
            PARTITION BY snapshots.game_id, snapshots.market_set
        )
    ORDER BY snapshots.game_id, consensus.market_key, consensus.player_id
"""

# The naive references. These run through the reader.

_TOTALS = """
        count(*) AS games,
        CAST(sum(line.seconds) AS BIGINT),
        CAST(sum(line.points) AS BIGINT),
        CAST(sum(line.oreb + line.dreb) AS BIGINT),
        CAST(sum(line.ast) AS BIGINT),
        CAST(sum(line.fg3m) AS BIGINT),
        CAST(sum(line.stl) AS BIGINT),
        CAST(sum(line.blk) AS BIGINT),
        CAST(sum(line.tov) AS BIGINT)
"""

# For each player on either team's roster in each game named: his games played this season, with any
# team, and what he did in them in all.
SEASON_TOTALS = f"""
    SELECT game.game_id, roster.team_id, roster.player_id, {_TOTALS}
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    JOIN known_player_games AS line
      ON line.player_id = roster.player_id
     AND line.season = game.season
     AND line.season_type <> 'preseason'
     AND line.seconds > 0
    WHERE game.game_id IN (SELECT unnest(?))
    GROUP BY game.game_id, roster.team_id, roster.player_id
    ORDER BY game.game_id, roster.team_id, roster.player_id
"""

# The same over the last games he played, of any season. The second parameter is how many.
LAST_GAMES_TOTALS = f"""
    WITH lines AS (
        SELECT game.game_id, roster.team_id, roster.player_id, line.seconds, line.points, line.oreb,
               line.dreb, line.ast, line.fg3m, line.stl, line.blk, line.tov,
               row_number() OVER (
                   PARTITION BY game.game_id, roster.team_id, roster.player_id
                   ORDER BY line.game_date DESC, line.game_id DESC
               ) AS games_back
        FROM known_schedule AS game
        JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
        JOIN known_player_games AS line
          ON line.player_id = roster.player_id
         AND line.season_type <> 'preseason'
         AND line.seconds > 0
        WHERE game.game_id IN (SELECT unnest(?))
    )
    SELECT line.game_id, line.team_id, line.player_id, {_TOTALS}
    FROM lines AS line
    WHERE line.games_back <= ?
    GROUP BY line.game_id, line.team_id, line.player_id
    ORDER BY line.game_id, line.team_id, line.player_id
"""

# The players on either team's roster in each game named who had played no game of an earlier season,
# the preseason's left out, and have no totals of an earlier season on file. They are mostly rookies.
# The totals are asked too because the box scores start in 2022-23: by the games alone, every
# veteran would be new in that season.
NEW_PLAYERS = """
    SELECT game.game_id, roster.player_id
    FROM known_schedule AS game
    JOIN known_rosters AS roster ON roster.team_id IN (game.home_team_id, game.away_team_id)
    WHERE game.game_id IN (SELECT unnest(?))
      AND NOT EXISTS (
          SELECT 1
          FROM known_player_games AS line
          WHERE line.player_id = roster.player_id
            AND line.season < game.season
            AND line.season_type <> 'preseason'
            AND line.seconds > 0
      )
      AND NOT EXISTS (
          SELECT 1
          FROM known_player_seasons AS totals
          WHERE totals.player_id = roster.player_id AND totals.season < game.season
      )
    ORDER BY game.game_id, roster.player_id
"""

# For each team of each game named: the players who started its last game before the game's date, the
# preseason's left out.
LAST_GAMES_STARTERS = """
    WITH sides AS (
        SELECT game.game_id, game.game_date, unnest([game.home_team_id, game.away_team_id]) AS team_id
        FROM known_schedule AS game
        WHERE game.game_id IN (SELECT unnest(?))
    ),
    last AS (
        SELECT sides.game_id, sides.team_id, max_by(line.game_id, line.game_date) AS last_game_id
        FROM sides
        JOIN known_player_games AS line
          ON line.team_id = sides.team_id
         AND line.game_date < sides.game_date
         AND line.season_type <> 'preseason'
        GROUP BY sides.game_id, sides.team_id
    )
    SELECT last.game_id, last.team_id, line.player_id
    FROM last
    JOIN known_player_games AS line ON line.game_id = last.last_game_id AND line.team_id = last.team_id
    WHERE coalesce(line.is_starter, FALSE) AND line.seconds > 0
    ORDER BY last.game_id, last.team_id, line.player_id
"""

# For each game named: the league's finished games this season and last, with the home teams' margins
# and both teams' points added up.
LEAGUE_TOTALS = """
    SELECT
        game.game_id,
        count(past.game_id) FILTER (WHERE past.season = game.season),
        CAST(sum(past.home_score - past.away_score) FILTER (WHERE past.season = game.season) AS BIGINT),
        CAST(sum(past.home_score + past.away_score) FILTER (WHERE past.season = game.season) AS BIGINT),
        count(past.game_id) FILTER (WHERE past.season = game.season - 1),
        CAST(sum(past.home_score - past.away_score) FILTER (WHERE past.season = game.season - 1) AS BIGINT),
        CAST(sum(past.home_score + past.away_score) FILTER (WHERE past.season = game.season - 1) AS BIGINT)
    FROM known_schedule AS game
    LEFT JOIN known_games AS past
      ON past.season IN (game.season, game.season - 1) AND past.season_type <> 'preseason'
    WHERE game.game_id IN (SELECT unnest(?))
    GROUP BY game.game_id
    ORDER BY game.game_id
"""

# The template coverage check.

# The seasons that have a finished regular season game in a stretch of dates.
SEASONS_OF_GAMES = """
    SELECT DISTINCT season
    FROM core.games
    WHERE game_date BETWEEN ? AND ? AND status = 'final' AND season_type = 'regular'
    ORDER BY season
"""

# One row for each player who was available in each finished regular season game of some seasons
# through a day, in the order the games were played: the game, how far apart it ended, the coach in
# charge of his team that day, whether he started and his time on the floor in seconds. A game belongs
# to the coach whose spell holds its date. The parameters are the first and last season and the day.
NIGHTS_PLAYED = f"""
    SELECT
        game.game_date, game.game_id, game.season, line.team_id,
        abs(game.home_score - game.away_score) AS margin,
        spell.coach,
        line.player_id,
        coalesce(line.is_starter, FALSE) AND coalesce(line.seconds, 0) > 0 AS started,
        coalesce(line.seconds, 0) AS seconds
    FROM core.games AS game
    JOIN core.player_games AS line USING (game_id)
    LEFT JOIN ref.coach_spells AS spell
        ON spell.team_id = line.team_id
        AND game.game_date BETWEEN spell.from_date AND coalesce(spell.to_date, DATE '9999-12-31')
    WHERE game.season BETWEEN ? AND ?
      AND game.game_date <= ?
      AND game.status = 'final'
      AND game.season_type = 'regular'
      AND {was_available("line")}
    ORDER BY game.game_date, game.tip_at, game.game_id, line.team_id, line.player_id
"""

# The rotations that were played. This statement is run through the feature builder's reader, opened
# the day after the games, as the draws' is. It gives every stint of the regulation of the games
# named, in the order they were played: the game, the home team and the visitor, when the stint
# started and ended in seconds from the tip, and the two fives. The parameters are the games and the
# seconds of regulation.
ROTATIONS_PLAYED = """
    SELECT
        stints.game_id, games.home_team_id, games.away_team_id, stints.start_seconds, stints.end_seconds,
        stints.home_player_ids, stints.away_player_ids
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.game_id IN (SELECT unnest($1)) AND stints.start_seconds < $2
    ORDER BY stints.game_id, stints.seq
"""

# The score as those games were played, through the same reader: when each possession of regulation
# began, in seconds from the tip, and the home team's margin then. The parameters are the same.
MARGINS_PLAYED = """
    SELECT DISTINCT
        game_id, possession_start_seconds,
        CASE WHEN is_home_offense THEN start_margin ELSE -start_margin END AS home_margin
    FROM known_chances
    WHERE game_id IN (SELECT unnest($1)) AND possession_start_seconds < $2
    ORDER BY game_id, possession_start_seconds, home_margin
"""

# The personal fouls of those games' regulation, through the same reader, in the order they were
# called: the game, the team and the player charged, the period, and the seconds from the tip. The
# parameters are the same.
FOULS_PLAYED = """
    SELECT game_id, team_id, player_id, period, elapsed_seconds
    FROM known_fouls
    WHERE game_id IN (SELECT unnest($1)) AND elapsed_seconds <= $2 AND period <= 4
    ORDER BY game_id, order_number, action_number
"""

# The fouls that aren't on a shot. Through the same reader, opened the day after the games, so that
# what such a foul is and what is left out are said once, in swish.features.queries. Every chance of
# the games named, heaves and garbage time left out, whoever ended it or nobody, in the order they
# were played: the game, the team with the ball, the five on offense and the five on defense, and
# whether it ended at the line with no shooting foul. The parameters are the games, and the margin
# and the seconds of the garbage-time rule.
OTHER_CHANCES_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.offense_player_ids, chance.defense_player_ids,
        chance.end_type = 'free_throws' AND NOT chance.is_shooting_foul
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {counted("$2", "$3")}
    ORDER BY chance.chance_id
"""

# And the fouls not on a shot of the same games, garbage time left out, in the order they were
# called: the game, the team with the ball, the two fives, who was charged and who drew it. The
# parameters are the same.
OTHER_FOULS_PLAYED = f"""
    SELECT
        foul.game_id, foul.offense_team_id, foul.offense_player_ids, foul.defense_player_ids,
        foul.player_id, foul.drawn_player_id
    FROM known_fouls AS foul
    WHERE foul.game_id IN (SELECT unnest($1))
        AND {AN_OTHER_FOUL}
        AND {fouls_counted("$2", "$3")}
    ORDER BY foul.game_id, foul.order_number, foul.action_number
"""

# And every personal foul of the same games by its kind, garbage time and all: how many there
# were, and how many were shooting fouls, fouls not on a shot, offensive fouls and double fouls. The
# rest are the offense's own that aren't offensive fouls, or in no possession. The parameter is the
# games.
FOUL_KINDS_PLAYED = f"""
    SELECT
        count(*),
        count(*) FILTER (foul.sub_type = 'shooting'),
        count(*) FILTER ({AN_OTHER_FOUL}),
        count(*) FILTER ({AN_OFFENSIVE_FOUL}),
        count(*) FILTER (foul.sub_type = 'double_personal')
    FROM known_fouls AS foul
    WHERE foul.game_id IN (SELECT unnest($1))
"""

# The player's night. Through the same reader, opened the day after the games. How many chances each
# player ended with each five he was on the floor in, in the games named, as the usage fit counts
# them: the game, the five on offense, the player and the count. The parameters are the games, and
# the margin and the seconds of the garbage-time rule.
ENDED_BY_FIVES_PLAYED = f"""
    SELECT chance.game_id, chance.offense_player_ids, chance.player_id, count(*)
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND len(chance.offense_player_ids) = 5
        AND chance.player_id IS NOT NULL
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$2", "$3")}
    GROUP BY chance.game_id, chance.offense_player_ids, chance.player_id
    ORDER BY chance.game_id, chance.offense_player_ids, chance.player_id
"""

# And each player's field goal attempts that drew no foul in the same games: the game, the player,
# and for each zone his attempts and how many went in. The parameters are the same.
CLEAN_SHOTS_PLAYED = f"""
    SELECT
        chance.game_id, chance.player_id,
        {clean_by_zone()}
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_SHOT}
        AND NOT chance.is_shooting_foul
        AND chance.player_id IS NOT NULL
        AND {one_of("chance.zone", SHOT_ZONES)}
        AND {counted("$2", "$3")}
    GROUP BY chance.game_id, chance.player_id
    ORDER BY chance.game_id, chance.player_id
"""

# The five on offense. Through the feature builder's reader, opened at a walk's first cutoff: how
# many chances each five had ended together on offense before the walk's first date, in the seasons
# named, counted as CHANCES_PLAYED counts them. The five is sorted. The parameters are the first
# season and the last, the walk's first date, and the margin and the seconds of the garbage-time
# rule.
FIVES_TOGETHER = f"""
    SELECT list_sort(chance.offense_player_ids), count(*)
    FROM known_chances AS chance
    WHERE chance.season BETWEEN $1 AND $2
        AND chance.season_type <> 'preseason'
        AND chance.game_date < $3
        AND len(chance.offense_player_ids) = 5
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$4", "$5")}
    GROUP BY 1
    ORDER BY 1
"""

# The draws of a chance. This one statement is run through the feature builder's reader, opened the
# day after the games, and names its view of the chances: who ended a chance, what a transition
# chance is and what is left out are then said once, in swish.features.queries, for the rates and
# for what they are scored on. It gives every chance of the games named that somebody ended, heaves
# and garbage time left out, in the order they were played: the game, the five on offense and the
# five on defense, and then CHANCE_COLUMNS of the chance itself: who ended it, how, the kind of
# turnover, the zone, whether the shot went in, whether it drew a shooting foul, whether the chance
# was in transition, what the shot was worth, and the free throws taken and made. After them is who
# was credited beside a shooter, CREDIT_COLUMNS of them: who assisted, who blocked, the type of
# rebound and who got it. Last are the two defenders credited against the player with the ball:
# who stole it and who was charged with the foul.
# The parameters are the games, and the margin and the seconds of the garbage-time rule.
CHANCE_COLUMNS = 10
CREDIT_COLUMNS = 4
CHANCES_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_player_ids, chance.defense_player_ids, chance.player_id,
        chance.end_type, chance.turnover_type, chance.zone, chance.is_made, chance.is_shooting_foul,
        {IN_TRANSITION}, chance.shot_value, chance.fta, chance.ftm,
        chance.assist_player_id, chance.block_player_id, chance.rebound_type, chance.rebound_player_id,
        chance.steal_player_id, chance.foul_player_id
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$2", "$3")}
    ORDER BY chance.chance_id
"""

# The tendencies of a team. Run through the feature builder's reader, opened the day after the games,
# as CHANCES_PLAYED is, so that what a first chance is and what transition is are said once. For
# each team in each game named: the team it played, the first chances of its possessions, the
# seconds they took between them, how many began with the ball won in play, and how many of those
# were in transition. The parameter is the games.
FIRST_CHANCES_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.defense_team_id,
        count(*),
        sum(chance.end_seconds - chance.start_seconds),
        count(*) FILTER ({WON_IN_PLAY}),
        count(*) FILTER ({IN_TRANSITION})
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_FIRST_CHANCE}
    GROUP BY chance.game_id, chance.offense_team_id, chance.defense_team_id
    ORDER BY chance.game_id, chance.offense_team_id
"""

# The flow of a possession. Run through the feature builder's reader, opened the day after the games,
# as CHANCES_PLAYED is. The chances of the games named whose start says how their shot clock began,
# but those the horn ended and heaves, in the order they were played: the game, the team with the
# ball and the team defending, the two fives, how the chance began, whether it was the first of its
# possession, the seconds it took, whether it was in transition, whether somebody ended it, whether it
# is outside garbage time, who ended it and how, the kind of turnover, the zone, whether the shot went
# in, whether it drew a shooting foul, and whether it was assisted. Pace and transition are scored on
# all of them and the rest only outside garbage time, as the features count each. The parameters are
# the games, and the margin and the seconds of the garbage-time rule.
FLOW_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.defense_team_id,
        chance.offense_player_ids, chance.defense_player_ids,
        chance.start_type, chance.seq = 1,
        {CHANCE_SECONDS},
        {IN_TRANSITION},
        {ENDED_BY_SOMEBODY},
        {counted("$2", "$3")},
        chance.player_id, chance.end_type, chance.turnover_type, chance.zone, chance.is_made,
        chance.is_shooting_foul, chance.assist_player_id IS NOT NULL
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_FRESH_START}
        AND {NOT_AT_THE_HORN}
        AND NOT chance.is_heave
    ORDER BY chance.chance_id
"""

# And the chances of the same games that began with less than a shot clock left in their period: the
# game, the period, how the chance began, the seconds left as it did, the seconds to the start of the next
# one or the horn, whether the horn ended it with no shot, whether it was a heave and whether it went in.
# The parameters are the games and the shot clock.
PERIOD_ENDS_PLAYED = f"""
    SELECT
        chance.game_id, chance.period, chance.start_type,
        {LEFT_AT_START},
        {SPENT},
        chance.end_type = 'period_end', chance.is_heave, chance.end_type = 'made_fg'
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {LEFT_AT_START} < $2
        AND {LEFT_AT_START} >= 0
    ORDER BY chance.chance_id
"""

# The penalty and the late game. Through the same reader, opened the day after the games: every chance of
# the games named, in the order they were played, with the defense's standing toward the penalty as it
# began. The game, the period, the team with the ball, the five on offense and the five on defense,
# the margin of the team with the ball as its possession began, the seconds left as the chance began
# and as it ended, its place in its possession and how it began, how it ended, whether it ended in a
# heave, whether it was in garbage time, whether it ended at the line with no shooting foul and with
# how many free throws, the defense's fouls toward the penalty before it and those of them in the last
# two minutes, the fouls not on a shot in it with the seconds to the first, null with none, and the
# seconds from its start to the start of the next one or the horn, by SPENT. The parameters are the
# games, and the margin and the seconds of the garbage-time rule.
STANDINGS_PLAYED = f"""
    WITH {
    with_standings(
        "chance.game_id IN (SELECT unnest($1))",
        "foul.game_id IN (SELECT unnest($1))",
        f''',
            chance.offense_team_id, chance.offense_player_ids, chance.defense_player_ids,
            chance.start_margin, chance.possession_start_seconds, chance.start_type, chance.is_heave,
            {SPENT} AS spent''',
    )
}
    SELECT
        chances.game_id, chances.period, chances.offense_team_id, chances.offense_player_ids,
        chances.defense_player_ids, chances.start_margin, chances.left_at_start,
        chances.left_at_start - (chances.end_seconds - chances.start_seconds), chances.seq,
        chances.start_type, chances.end_type, chances.is_heave,
        abs(chances.start_margin) >= $2 AND chances.possession_start_seconds > $3,
        chances.end_type = 'free_throws' AND NOT coalesce(chances.is_shooting_foul, false),
        coalesce(chances.fta, 0), before.fouls, before.late, coalesce(during.fouls, 0), during.first_after,
        chances.spent
    FROM chances
    JOIN before ON before.chance_id = chances.chance_id
    LEFT JOIN during ON during.chance_id = chances.chance_id
    WHERE chances.left_at_start >= 0
    ORDER BY chances.game_id, chances.start_seconds, chances.chance_id
"""

# Crashing the glass. Run through the feature builder's reader, opened the day after the games, as
# CHANCES_PLAYED is. The rebounded misses of the games named, by who was on the floor: the game,
# the team on offense and the team on defense, the five on offense and the five on defense, each
# from the lowest id up, how many misses were rebounded and how many of them went to the offense,
# to a player or to the team. A miss with other than five listed on a side is left out, with heaves
# and garbage time. The parameters are the games, and the margin and the seconds of the
# garbage-time rule.
REBOUNDS_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.defense_team_id,
        list_sort(chance.offense_player_ids), list_sort(chance.defense_player_ids),
        count(*),
        count(*) FILTER (chance.rebound_type IN ('offensive', 'team_offensive'))
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_REBOUND}
        AND len(chance.offense_player_ids) = 5
        AND len(chance.defense_player_ids) = 5
        AND {counted("$2", "$3")}
    GROUP BY ALL
    ORDER BY ALL
"""

# Lineup pace. Run through the feature builder's reader, opened the day after the games, as
# FIRST_CHANCES_PLAYED is. The first chances of the games named, by who had the ball: the game, the
# team on offense and the team on defense, the five on offense from the lowest id up, how many
# first chances they had and the seconds those took between them. A chance with other than five
# listed on offense is left out. The parameter is the games.
FIRST_CHANCES_BY_FIVES_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.defense_team_id,
        list_sort(chance.offense_player_ids),
        count(*),
        sum(chance.end_seconds - chance.start_seconds)
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_FIRST_CHANCE}
        AND len(chance.offense_player_ids) = 5
    GROUP BY ALL
    ORDER BY ALL
"""

# Rebounding size. Run through the feature builder's reader, opened the day after the games: how
# many chances each five ended together on offense in the games named, counted as FIVES_TOGETHER
# counts them, so that a walk can keep that count up as it goes. The five is sorted. The parameters
# are the games, and the margin and the seconds of the garbage-time rule.
FIVES_PLAYED = f"""
    SELECT list_sort(chance.offense_player_ids), count(*)
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND len(chance.offense_player_ids) = 5
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$2", "$3")}
    GROUP BY 1
    ORDER BY 1
"""

# Ball handling. Run through the feature builder's reader, opened the day after the games: how
# many chances each player ended with each five he was on offense in, in the games named, counted
# as FIVES_PLAYED counts them: the game, the five as it is listed, the player and the count. The
# parameters are the games, and the margin and the seconds of the garbage-time rule.
ENDED_BY_FIVES_PLAYED = f"""
    SELECT chance.game_id, chance.offense_player_ids, chance.player_id, count(*)
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND len(chance.offense_player_ids) = 5
        AND chance.player_id IS NOT NULL
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$2", "$3")}
    GROUP BY ALL
    ORDER BY ALL
"""

# The team's foul tendency. Run through the feature builder's reader, opened the day after the
# games. The tries of the games named, by who took them against whom: the game, the team on
# defense, its five from the lowest id up, the shooter and what the try was worth, how many such
# tries there were and how many drew a shooting foul. A try with other than five listed on defense
# is left out, with heaves and garbage time. The parameters are the games, and the margin and the
# seconds of the garbage-time rule.
TRIES_PLAYED = f"""
    SELECT
        chance.game_id, chance.defense_team_id, list_sort(chance.defense_player_ids),
        chance.player_id, chance.shot_value,
        count(*),
        count(*) FILTER (chance.is_shooting_foul)
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_TRY}
        AND chance.player_id IS NOT NULL
        AND chance.shot_value IN (2, 3)
        AND len(chance.defense_player_ids) = 5
        AND {counted("$2", "$3")}
    GROUP BY ALL
    ORDER BY ALL
"""

# The shot profile a defense allows. Run through the feature builder's reader, opened the day after
# the games, as CHANCES_PLAYED is. The field goal attempts of the games named, by who took them and
# who defended: the game, the team on defense, the five defenders from the lowest id up, the
# shooter, whether the chance was in transition, the attempts, how many were threes and how many
# were at the rim. A chance with other than five listed on defense is left out, with heaves and
# garbage time, as E4 leaves them out. The parameters are the games, and the margin and the seconds
# of the garbage-time rule.
SHOTS_PLAYED = f"""
    SELECT
        chance.game_id, chance.defense_team_id, list_sort(chance.defense_player_ids),
        chance.player_id, {IN_TRANSITION},
        count(*),
        count(*) FILTER (chance.shot_value = 3),
        count(*) FILTER (chance.zone = '{RIM}')
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {A_SHOT}
        AND chance.player_id IS NOT NULL
        AND {one_of("chance.zone", SHOT_ZONES)}
        AND len(list_distinct(chance.defense_player_ids)) = 5
        AND {counted("$2", "$3")}
    GROUP BY ALL
    ORDER BY ALL
"""

# And every chance of the same games, whoever ended it or nobody, by the two fives on the floor:
# the game, the team with the ball and the team on defense, the five on offense and the five on
# defense, and how many chances they played. A chance with other than five listed on a side is left
# out. The parameters are the same.
CHANCES_BY_FIVES_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.defense_team_id,
        list_sort(chance.offense_player_ids), list_sort(chance.defense_player_ids),
        count(*)
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND len(chance.offense_player_ids) = 5
        AND len(chance.defense_player_ids) = 5
        AND {counted("$2", "$3")}
    GROUP BY ALL
    ORDER BY ALL
"""

# And how many fouls not on a shot each team drew in each of the same games, garbage time left
# out: the game, the team with the ball and the count. The parameters are the same.
OTHER_FOULS_DRAWN_PLAYED = f"""
    SELECT foul.game_id, foul.offense_team_id, count(*)
    FROM known_fouls AS foul
    WHERE foul.game_id IN (SELECT unnest($1))
        AND {AN_OTHER_FOUL}
        AND {fouls_counted("$2", "$3")}
    GROUP BY ALL
    ORDER BY ALL
"""

# The game state (H1). Through the feature builder's reader, opened after the games: every stint of
# their regulation with five on each side and a possession in it, as the feature reads them. The game,
# whether it was on a neutral floor, when the stint started in seconds from the tip, the home team's
# margin then, the two fives, and each team's possessions and points in it. Garbage time is left out.
# The parameters are the games, the margin and the seconds of the garbage-time rule, and the seconds
# of regulation.
STINTS_PLAYED = """
    SELECT
        stints.game_id, games.is_neutral_site, stints.start_seconds, stints.start_margin,
        stints.home_player_ids, stints.away_player_ids, stints.home_possessions, stints.home_points,
        stints.away_possessions, stints.away_points
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.game_id IN (SELECT unnest($1))
        AND len(stints.home_player_ids) = 5
        AND len(stints.away_player_ids) = 5
        AND stints.home_possessions + stints.away_possessions > 0
        AND NOT (abs(stints.start_margin) >= $2 AND stints.start_seconds > $3)
        AND stints.start_seconds < $4
    ORDER BY stints.game_id, stints.seq
"""

# Every stint of the regulation of the games named, garbage time in, in the order they were played,
# in the form of the feature builder's EVERY_STINT, to find where both benches were emptied. The
# parameters are the games and the seconds of regulation.
EVERY_STINT_PLAYED = """
    SELECT
        stints.game_id, games.is_neutral_site, stints.start_seconds, stints.start_margin,
        stints.home_player_ids, stints.away_player_ids, stints.home_possessions, stints.home_points,
        stints.away_possessions, stints.away_points, stints.end_seconds, games.home_team_id,
        games.away_team_id
    FROM known_stints AS stints
    JOIN known_games AS games ON games.game_id = stints.game_id
    WHERE stints.game_id IN (SELECT unnest($1))
        AND stints.start_seconds < $2
    ORDER BY stints.game_date, games.tip_at, stints.game_id, stints.seq
"""

# Every coaching change whose new coach took over in a stretch of dates: the team, the new coach and
# the day his spell began, for each spell that has another of the same team's before it. The
# parameters are the first and last day.
COACHING_CHANGES = """
    SELECT spell.team_id, spell.coach, spell.from_date
    FROM ref.coach_spells AS spell
    WHERE spell.from_date BETWEEN ? AND ?
      AND EXISTS (
          SELECT 1 FROM ref.coach_spells AS before
          WHERE before.team_id = spell.team_id AND before.from_date < spell.from_date
      )
    ORDER BY spell.from_date, spell.team_id
"""

# A team's first finished regular season games from a day to another: the date, the game, its tip
# and its season. The parameters are the team, the first day, the last day and how many.
FIRST_GAMES_FROM = """
    SELECT game_date, game_id, tip_at, season
    FROM core.games
    WHERE ? IN (home_team_id, away_team_id)
      AND game_date BETWEEN ? AND ?
      AND status = 'final'
      AND season_type = 'regular'
    ORDER BY game_date, tip_at, game_id
    LIMIT ?
"""

# The bets (swish.backtest.bets): the close, what happened, and the live runs' stored edges.

# Every row of the pricer's consensus at the closing snapshots of the games named: each market's
# every side and line, alternate lines and one-sided markets among them, which the bets' closing
# chances are read from. A close taken more than 10 minutes before the start is left out, and where
# a game has closes of a market set made for different times, the newest is read.
CLOSING_VIEW = """
    SELECT snapshots.game_id, consensus.snapshot_id, consensus.market_key, consensus.player_id,
        consensus.outcome, consensus.line, consensus.market_prob, consensus.market_prob_power,
        consensus.n_books, consensus.avg_vig, consensus.is_thin, consensus.is_one_sided
    FROM market.odds_snapshots AS snapshots
    JOIN market.consensus AS consensus ON consensus.snapshot_id = snapshots.snapshot_id
    WHERE snapshots.game_id IN (SELECT unnest(?))
        AND snapshots.snapshot_label = 'closing'
        AND NOT snapshots.is_late_close
    QUALIFY coalesce(snapshots.slot_at, snapshots.snapshot_at)
        = max(coalesce(snapshots.slot_at, snapshots.snapshot_at)) OVER (
            PARTITION BY snapshots.game_id, snapshots.market_set
        )
    ORDER BY snapshots.game_id, consensus.market_key, consensus.player_id NULLS FIRST,
        consensus.outcome, consensus.line NULLS FIRST
"""

# The closing snapshots with prices of the games named that aren't late, read by the pricer or not.
CLOSING_SNAPSHOT_IDS = """
    SELECT snapshot_id
    FROM market.odds_snapshots
    WHERE game_id IN (SELECT unnest(?)) AND snapshot_label = 'closing' AND NOT is_late_close
        AND prices > 0
    ORDER BY snapshot_id
"""

# The final score of each game named that has one.
FINAL_SCORES = """
    SELECT game_id, home_score, away_score
    FROM core.games
    WHERE game_id IN (SELECT unnest(?))
      AND status = 'final'
      AND home_score IS NOT NULL
      AND away_score IS NOT NULL
"""

# What each player who played did in the games named, in the order ``swish.backtest.bets.player_line``
# takes them, after his seconds.
PLAYER_LINES = """
    SELECT game_id, player_id, seconds, points, oreb + dreb, ast, fg3m, stl, blk, tov, fgm, ftm, fta
    FROM core.player_games
    WHERE game_id IN (SELECT unnest(?)) AND seconds > 0
    ORDER BY game_id, player_id
"""

# Every finished game up to a date with a final score, of any season type: the games whose closes
# say how results fall around closing lines.
GAMES_THROUGH = """
    SELECT game_id
    FROM core.games
    WHERE game_date <= ? AND status = 'final' AND home_score IS NOT NULL AND away_score IS NOT NULL
    ORDER BY game_id
"""

# The games of one date that have a live run at one of the three cutoffs that passed its checks,
# each with that date.
LIVE_GAMES = """
    SELECT DISTINCT games.game_id, games.game_date
    FROM core.games AS games
    JOIN api.latest_runs AS latest ON latest.game_id = games.game_id
    WHERE games.game_date = ? AND latest.cutoff_label IS NOT NULL
    ORDER BY games.game_id
"""

# The newest live run of each of the three cutoffs of the games named.
LIVE_SCORED_RUNS = """
    SELECT game_id, run_id, cutoff_label
    FROM api.latest_runs
    WHERE game_id IN (SELECT unnest(?)) AND cutoff_label IS NOT NULL
    ORDER BY game_id, cutoff_at, run_id
"""

# A run's stored edges against some snapshots, in ``swish.pricer.compare.Edge``'s order, each with
# whether the market it was set against was thin and whether it had one side alone.
STORED_EDGES = """
    SELECT edges.snapshot_id, edges.market_key, edges.player_id, edges.outcome, edges.line,
        edges.model_prob, edges.market_prob, edges.edge, edges.blend_prob, edges.best_book_key,
        edges.best_line, edges.best_price_decimal, edges.best_model_prob, edges.prob_se, edges.ev,
        edges.is_off_market, edges.status,
        coalesce(consensus.is_thin, false), coalesce(consensus.is_one_sided, false)
    FROM output.market_edges AS edges
    LEFT JOIN market.consensus AS consensus
        ON consensus.snapshot_id = edges.snapshot_id
        AND consensus.market_key = edges.market_key
        AND consensus.player_id IS NOT DISTINCT FROM edges.player_id
        AND consensus.outcome = edges.outcome
        AND consensus.line IS NOT DISTINCT FROM edges.line
    WHERE edges.run_id = ? AND edges.snapshot_id IN (SELECT unnest(?))
    ORDER BY edges.snapshot_id, edges.market_key, edges.player_id NULLS FIRST, edges.outcome,
        edges.line NULLS FIRST
"""

# A run's stored projections of its players, a row for each player and statistic over the full game.
PLAYER_PROJECTIONS = """
    SELECT entity_id, stat_name, mean, p10, p25, p75, p90
    FROM output.projections
    WHERE run_id = ? AND entity_type = 'player' AND period = 'full_game'
    ORDER BY entity_id, stat_name
"""

# A run's stored projections of the game: its margin and its total points.
GAME_PROJECTIONS = """
    SELECT stat_name, mean, p10, p25, p75, p90
    FROM output.projections
    WHERE run_id = ? AND entity_type = 'game' AND period = 'full_game'
    ORDER BY stat_name
"""

# The shadow run of a scored run: the newest that names it as its base and passed its checks. With it,
# the game and cutoff they share and the overrides the scored run applied.
SHADOW_OF = """
    SELECT shadow.run_id, live.game_id, live.cutoff_at, live.override_ids
    FROM output.projection_runs AS shadow
    JOIN output.projection_runs AS live ON live.run_id = shadow.base_run_id
    WHERE shadow.run_type = 'shadow' AND shadow.checks_passed AND live.run_id = ?
    ORDER BY shadow.run_at DESC, shadow.run_id DESC
    LIMIT 1
"""

# What a run projects of the game and of some players over the full game, with each player's share of
# the simulated games he took the floor in. His mean is over those games alone.
EXPECTED = """
    SELECT entity_type, entity_id, stat_name, mean, p_plays
    FROM output.projections
    WHERE run_id = $1 AND period = 'full_game'
      AND (entity_type = 'game' OR (entity_type = 'player' AND entity_id IN (SELECT unnest($2))))
    ORDER BY entity_type, entity_id, stat_name
"""

# The residual audit (swish.backtest.audit).

# The run each finished game of some dates is audited on: of its newest live runs at the three cutoffs
# that passed their checks, one whose inputs were up to date, by the order the cutoffs are given in.
AUDITED_RUNS = """
    SELECT games.game_id, latest.run_id
    FROM core.games AS games
    JOIN api.latest_runs AS latest ON latest.game_id = games.game_id
    JOIN output.projection_runs AS runs ON runs.run_id = latest.run_id
    WHERE games.game_date BETWEEN $1 AND $2
        AND games.status = 'final' AND games.home_score IS NOT NULL AND games.away_score IS NOT NULL
        AND latest.cutoff_label IN (SELECT unnest($3))
        AND coalesce(len(json_keys(runs.stale_inputs)), 0) = 0
    QUALIFY row_number() OVER (
        PARTITION BY games.game_id
        ORDER BY list_position($3, latest.cutoff_label), latest.cutoff_at DESC, latest.run_id DESC
    ) = 1
    ORDER BY games.game_id
"""

# What some runs project over the full game, with how far each figure ranges.
AUDITED_PROJECTIONS = """
    SELECT run_id, entity_type, entity_id, stat_name, mean, sd, p_plays
    FROM output.projections
    WHERE run_id IN (SELECT unnest(?)) AND period = 'full_game' AND mean IS NOT NULL
    ORDER BY run_id, entity_type, entity_id, stat_name
"""

# Each team of some games, with whether it is the home team.
TEAMS_OF_GAMES = """
    SELECT game_id, home_team_id, away_team_id FROM core.games WHERE game_id IN (SELECT unnest(?))
"""

# The shots of everyone in the box scores of some games, and whether he played and has them: those who
# sat are among them, with their team.
SHOTS_TAKEN = """
    SELECT game_id, team_id, player_id, coalesce(seconds, 0) > 0 AND fgm IS NOT NULL AND fga IS NOT NULL,
        coalesce(fgm, 0), coalesce(fga, 0), coalesce(fg3m, 0), coalesce(fg3a, 0), coalesce(ftm, 0),
        coalesce(fta, 0)
    FROM core.player_games
    WHERE game_id IN (SELECT unnest(?))
    ORDER BY game_id, player_id
"""

# How many possessions each team had in some games.
POSSESSIONS_HAD = """
    SELECT game_id, offense_team_id, count(*)
    FROM core.possessions
    WHERE game_id IN (SELECT unnest(?))
    GROUP BY game_id, offense_team_id
"""

# The flags of some games that somebody has reviewed or written a note on.
REVIEWED_FLAGS = """
    SELECT run_id, entity_id, stat_name
    FROM output.residual_flags
    WHERE game_id IN (SELECT unnest(?)) AND (is_reviewed OR note IS NOT NULL)
"""

# Take away the flags of some games that no longer hold, by the runs, entities and statistics of those
# that do. One that somebody has reviewed or written a note on stays, whatever the numbers say now.
DROP_FLAGS = """
    DELETE FROM output.residual_flags AS flags
    WHERE flags.game_id IN (SELECT unnest($1)) AND NOT flags.is_reviewed AND flags.note IS NULL
        AND NOT EXISTS (
            SELECT 1
            FROM (
                SELECT unnest(CAST($2 AS VARCHAR[])) AS run_id, unnest(CAST($3 AS VARCHAR[])) AS entity_id,
                    unnest(CAST($4 AS VARCHAR[])) AS stat_name
            ) AS found
            WHERE found.run_id = flags.run_id AND found.entity_id = flags.entity_id
                AND found.stat_name = flags.stat_name
        )
"""

# Write flags, in place of the numbers a flag had. What a person said of it is never touched.
WRITE_FLAGS = """
    INSERT INTO output.residual_flags (
        run_id, game_id, entity_id, stat_name, projected, actual, z_score, kind
    )
    SELECT unnest(CAST($1 AS VARCHAR[])), unnest(CAST($2 AS VARCHAR[])), unnest(CAST($3 AS VARCHAR[])),
        unnest(CAST($4 AS VARCHAR[])), unnest(CAST($5 AS DOUBLE[])), unnest(CAST($6 AS DOUBLE[])),
        unnest(CAST($7 AS DOUBLE[])), unnest(CAST($8 AS VARCHAR[]))
    ON CONFLICT (run_id, entity_id, stat_name) DO UPDATE SET
        projected = EXCLUDED.projected, actual = EXCLUDED.actual, z_score = EXCLUDED.z_score,
        kind = EXCLUDED.kind
"""

# The record of a backtest and its scores.
BACKTEST_TABLES = """
    SELECT count(*)
    FROM information_schema.tables
    WHERE table_schema = 'output' AND table_name IN ('backtest_runs', 'backtest_scores')
"""

DELETE_BACKTEST_RUN = "DELETE FROM output.backtest_runs WHERE backtest_run_id = ?"

DELETE_BACKTEST_SCORES = "DELETE FROM output.backtest_scores WHERE backtest_run_id = ?"

INSERT_BACKTEST_RUN = """
    INSERT INTO output.backtest_runs (
        backtest_run_id, description, start_date, end_date, cutoff_rule, layers, hypothesis, level, split,
        roster_mode, feature_set_id, n_sims, reference_run_id, scores_path, verdict, code_commit, created_at
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

INSERT_BACKTEST_SCORES = """
    INSERT INTO output.backtest_scores (backtest_run_id, segment, metric, value, n, ci_low, ci_high)
    SELECT ?, unnest(CAST(? AS VARCHAR[])), unnest(CAST(? AS VARCHAR[])), unnest(CAST(? AS DOUBLE[])),
        unnest(CAST(? AS INTEGER[])), unnest(CAST(? AS DOUBLE[])), unnest(CAST(? AS DOUBLE[]))
"""

# The live days scored so far, by their rows in output.backtest_runs: each day's own row, with bets
# or without. The row of every day as one is given by its ID and left out: on the first day it too
# starts and ends on one date.
LIVE_DAYS_SCORED = """
    SELECT start_date
    FROM output.backtest_runs
    WHERE split = 'live' AND start_date = end_date AND backtest_run_id <> ?
    ORDER BY start_date
"""


def _file(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


def write_rows(file: str, dates: Sequence[str] = ()) -> str:
    """Write the arrays the caller holds under the name ``rows`` to a Parquet file, the columns
    named in ``dates`` as dates."""
    replaced = ", ".join(f'CAST("{name}" AS DATE) AS "{name}"' for name in dates)
    columns = f"* REPLACE ({replaced})" if dates else "*"
    return f"COPY (SELECT {columns} FROM rows) TO {_file(file)} (FORMAT PARQUET, COMPRESSION ZSTD)"


READ_ROWS = "SELECT * FROM read_parquet(?)"

# The stage 3 candidates. Through the same reader, opened the day after the games: every chance of the
# games named that somebody ended, heaves and garbage time left out, in the order they were played. The
# game, the team with the ball, the five on offense, the five on defense, who ended it, how, the kind of
# turnover, the zone, whether the shot went in, whether it drew a shooting foul, whether the chance was in
# transition, and who was credited with the steal and with the shooting foul. The parameters are the
# games, and the margin and the seconds of the garbage-time rule.
GUARDED_PLAYED = f"""
    SELECT
        chance.game_id, chance.offense_team_id, chance.offense_player_ids, chance.defense_player_ids,
        chance.player_id, chance.end_type, chance.turnover_type, chance.zone, chance.is_made,
        chance.is_shooting_foul, {IN_TRANSITION}, chance.steal_player_id, chance.foul_player_id,
        chance.shot_value, chance.period, {LEFT_AT_START}
    FROM known_chances AS chance
    WHERE chance.game_id IN (SELECT unnest($1))
        AND {ENDED_BY_SOMEBODY}
        AND {counted("$2", "$3")}
    ORDER BY chance.chance_id
"""

# And who guarded whom in the same games, from the matchup box score: the game, the player on offense, the
# defender, and the possessions he guarded him for. The parameter is the games.
MATCHUPS_PLAYED = """
    SELECT
        matchup.game_id, matchup.off_player_id, matchup.def_player_id,
        CAST(matchup.partial_possessions AS DOUBLE)
    FROM known_matchups AS matchup
    WHERE matchup.game_id IN (SELECT unnest($1))
        AND matchup.partial_possessions > 0
    ORDER BY matchup.game_id, matchup.off_player_id, matchup.def_player_id
"""
