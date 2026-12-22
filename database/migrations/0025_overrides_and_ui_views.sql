-- What the overrides and the first pages of the UI read, and the blend at the best price. The design
-- is in the UI and overrides tab and the Database schema tab. What was chosen is in
-- docs/decisions/2026-12-21-overrides-and-the-ui.md.

-- What a flag is decided on. blend_prob is the blend at the market's line, but a bet is made at the
-- best price's line, which can be another one. So the pricer keeps the blend at that line too, and the
-- expected profit it gives. Both are empty on the rows written before this migration.
ALTER TABLE output.market_edges ADD COLUMN best_blend_prob DOUBLE;
ALTER TABLE output.market_edges ADD COLUMN blend_ev DOUBLE;

-- The same rows as before, with the two new columns. DuckDB goes on listing the columns a view was made
-- with until something reads it, so it is made again.
CREATE OR REPLACE VIEW api.latest_edges AS
WITH newest_runs AS (
    SELECT latest.game_id, latest.run_id
    FROM api.latest_runs AS latest
    JOIN core.games AS games ON games.game_id = latest.game_id
    WHERE latest.is_newest AND games.status = 'scheduled'
),
priced AS (
    SELECT DISTINCT edges.run_id, edges.snapshot_id, edges.market_key, snapshots.snapshot_at
    FROM output.market_edges AS edges
    JOIN newest_runs USING (run_id)
    JOIN market.odds_snapshots AS snapshots ON snapshots.snapshot_id = edges.snapshot_id
),
newest_snapshots AS (
    SELECT run_id, snapshot_id, market_key
    FROM priced
    QUALIFY row_number() OVER (
        PARTITION BY run_id, market_key ORDER BY snapshot_at DESC, snapshot_id DESC
    ) = 1
)
SELECT newest_runs.game_id, edges.*
FROM output.market_edges AS edges
JOIN newest_snapshots USING (run_id, snapshot_id, market_key)
JOIN newest_runs USING (run_id);

-- The saved overrides that apply to one game at one cutoff: the one rule the scheduler, the
-- overrides component and the UI read. The feature builder has the same rule in its own statements,
-- A6 and B12, which read the past through the cutoff. tests/overrides/test_asof_parity.py holds the
-- two to the same answer.
--
-- - A row counts if it was entered at or before the cutoff and hadn't been withdrawn or expired by
--   then. A draft never does.
-- - It applies to the game if it names the game, or names none and doesn't expire before the tip.
-- - A player's row needs him on either team's roster as it was known at the cutoff, and is given
--   with that team. Only a note may be for a whole team, one of the two that play.
-- - One row stands for each player, or team, and type. One that names the game outranks one that
--   doesn't, and between two alike the later entry stands. A chance of playing outside 0 to 1, or
--   minutes outside 0 to 48, is passed over before that, so an earlier entry that is in range stands.
-- - A chance of playing is overtaken if the lineups file changed what it says of the player after the
--   entry: whether he is active, or whether he is in a confirmed five. The run then uses the file.
--
-- It is a macro, so the data dictionary, which lists tables and views, doesn't hold it. Its columns
-- are described in src/swish/overrides/README.md. It reads nothing from the market schema.
CREATE MACRO api.overrides_asof(p_game_id, p_cutoff_at) AS TABLE
WITH asked AS (
    SELECT
        games.game_id, games.tip_at, games.home_team_id, games.away_team_id,
        CAST(p_cutoff_at AS TIMESTAMPTZ) AS cutoff_at
    FROM core.games AS games
    WHERE games.game_id = CAST(p_game_id AS VARCHAR)
),
in_force AS (
    SELECT saved.*
    FROM asked
    JOIN model.overrides AS saved
        ON saved.entered_at <= asked.cutoff_at
        AND (saved.withdrawn_at IS NULL OR saved.withdrawn_at > asked.cutoff_at)
        AND saved.expires_at > asked.cutoff_at
        AND (
            saved.game_id = asked.game_id
            OR (saved.game_id IS NULL AND (asked.tip_at IS NULL OR saved.expires_at >= asked.tip_at))
        )
    WHERE NOT saved.is_draft
        AND CASE saved.override_type
            WHEN 'availability' THEN coalesce(saved.value BETWEEN 0 AND 1, FALSE)
            WHEN 'minutes_cap' THEN coalesce(saved.value > 0 AND saved.value <= 48, FALSE)
            WHEN 'minutes_target' THEN coalesce(saved.value > 0 AND saved.value <= 48, FALSE)
            ELSE TRUE
        END
),
covering AS (
    SELECT in_force.* REPLACE (rosters.team_id AS team_id)
    FROM asked
    JOIN ref.rosters AS rosters
        ON rosters.team_id IN (asked.home_team_id, asked.away_team_id)
        AND rosters.known_at <= asked.cutoff_at
        AND (rosters.end_known_at IS NULL OR rosters.end_known_at > asked.cutoff_at)
    JOIN in_force ON in_force.player_id = rosters.player_id
    UNION ALL
    SELECT in_force.*
    FROM asked
    JOIN in_force ON in_force.team_id IN (asked.home_team_id, asked.away_team_id)
    WHERE in_force.player_id IS NULL AND in_force.override_type = 'note'
),
standing AS (
    SELECT *
    FROM covering
    QUALIFY row_number() OVER (
        PARTITION BY
            coalesce(player_id, -1), CASE WHEN player_id IS NULL THEN team_id ELSE -1 END, override_type
        ORDER BY game_id IS NOT NULL DESC, entered_at DESC, override_id DESC
    ) = 1
),
said AS (
    SELECT
        lineups.player_id, lineups.known_at, lineups.is_active,
        lineups.lineup_type = 'confirmed' AND coalesce(lineups.is_starter, FALSE) AS is_confirmed_starter
    FROM asked
    JOIN pregame.lineups AS lineups
        ON lineups.game_id = asked.game_id AND lineups.known_at <= asked.cutoff_at
    WHERE lineups.lineup_type <> 'actual'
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
)
SELECT
    standing.override_id,
    standing.game_id,
    standing.team_id,
    standing.player_id,
    standing.override_type,
    standing.value,
    standing.value_text,
    standing.reason,
    standing.source,
    standing.entered_at,
    standing.expires_at,
    standing.override_type <> 'note' AS affects_model,
    standing.override_type = 'availability'
        AND coalesce(posted.says_something AND posted.changed_at > standing.entered_at, FALSE)
        AS is_overtaken
FROM standing
LEFT JOIN posted ON posted.player_id = standing.player_id;

-- One row per game, for the Slate page: the schedule and the score, the two teams, how rested they
-- are, the newest live run, the newest one that can be shown, and the news. Two runs are named apart
-- because a run that failed its checks is told of but its numbers aren't shown.
--
-- The news is counted as it stands now, or as it stood just before the tip of a game that has tipped.
-- The overrides are those api.overrides_asof gives, so there is one rule for what applies. The
-- injury report is the newest that lists any game of the day, so a player it no longer lists isn't
-- counted from an older one. Each count is worked out for the games asked for and for no others.
CREATE VIEW api.slate_games AS
SELECT
    context.game_id,
    context.season,
    context.season_type,
    context.is_cup,
    context.game_date,
    context.tip_at,
    context.status,
    context.is_neutral_site,
    context.home_team_id,
    home.abbreviation AS home_abbreviation,
    home.city || ' ' || home.name AS home_name,
    context.away_team_id,
    away.abbreviation AS away_abbreviation,
    away.city || ' ' || away.name AS away_name,
    games.home_score,
    games.away_score,
    context.venue_name,
    context.venue_city,
    context.home_rest_days,
    context.home_is_back_to_back,
    context.away_rest_days,
    context.away_is_back_to_back,
    newest.run_id AS newest_run_id,
    newest.run_at AS newest_run_at,
    newest.checks_passed AS newest_run_passed,
    passing.run_id,
    passing.run_at,
    passing.cutoff_at,
    passing.cutoff_label,
    passing.stage,
    passing.n_sims,
    passing.stale_inputs,
    passing.override_ids,
    passing.sims_path,
    applied.overrides_in_force,
    printed.report_at AS injury_report_at,
    listed.players_out,
    listed.players_doubtful,
    listed.players_questionable
FROM api.game_context AS context
JOIN core.games AS games ON games.game_id = context.game_id
LEFT JOIN ref.teams AS home ON home.team_id = context.home_team_id
LEFT JOIN ref.teams AS away ON away.team_id = context.away_team_id
LEFT JOIN LATERAL (
    SELECT runs.run_id, runs.run_at, runs.checks_passed
    FROM output.projection_runs AS runs
    WHERE runs.game_id = context.game_id AND runs.run_type = 'live'
    ORDER BY runs.run_at DESC, runs.run_id DESC
    LIMIT 1
) AS newest ON TRUE
LEFT JOIN LATERAL (
    SELECT runs.*
    FROM output.projection_runs AS runs
    WHERE runs.game_id = context.game_id AND runs.run_type = 'live' AND runs.checks_passed
    ORDER BY runs.run_at DESC, runs.run_id DESC
    LIMIT 1
) AS passing ON TRUE
LEFT JOIN LATERAL (
    SELECT least(context.tip_at - INTERVAL 1 MICROSECOND, current_timestamp) AS at
) AS moment ON TRUE
LEFT JOIN LATERAL (
    SELECT count(*) AS overrides_in_force
    FROM api.overrides_asof(context.game_id, moment.at)
) AS applied ON TRUE
LEFT JOIN LATERAL (
    SELECT max(reports.report_at) AS report_at
    FROM core.games AS same_day
    JOIN pregame.injury_reports AS reports ON reports.game_id = same_day.game_id
    WHERE same_day.game_date = context.game_date AND reports.report_at <= moment.at
) AS printed ON TRUE
LEFT JOIN LATERAL (
    SELECT
        count(*) FILTER (WHERE reports.status = 'out') AS players_out,
        count(*) FILTER (WHERE reports.status = 'doubtful') AS players_doubtful,
        count(*) FILTER (WHERE reports.status = 'questionable') AS players_questionable
    FROM pregame.injury_reports AS reports
    WHERE reports.game_id = context.game_id AND reports.report_at = printed.report_at
) AS listed ON TRUE;

-- Every stored edge with the words and times a page shows beside it, for any run of any game on any
-- date. api.latest_edges is only for games still to be played. A run is priced against many snapshots
-- and all of them are here: a reader that wants the newest picks it by snapshot_at among the rows of
-- the runs it asked for. A window over the whole table here would be worked out for every run ever
-- priced.
CREATE VIEW api.run_edges AS
SELECT
    runs.game_id,
    runs.run_type,
    runs.cutoff_label,
    runs.cutoff_at,
    runs.run_at,
    runs.stale_inputs,
    edges.*,
    snapshots.market_set,
    snapshots.snapshot_label,
    snapshots.snapshot_at,
    snapshots.slot_at,
    consensus.n_books,
    consensus.avg_vig,
    consensus.is_thin,
    consensus.is_one_sided,
    markets.scope,
    markets.period,
    markets.stat_name,
    markets.description AS market_description,
    markets.collect_group,
    players.full_name AS player_name,
    books.name AS best_book_name
FROM output.market_edges AS edges
JOIN output.projection_runs AS runs ON runs.run_id = edges.run_id
JOIN market.odds_snapshots AS snapshots ON snapshots.snapshot_id = edges.snapshot_id
LEFT JOIN market.consensus AS consensus
    ON consensus.snapshot_id = edges.snapshot_id
    AND consensus.market_key = edges.market_key
    AND consensus.player_id IS NOT DISTINCT FROM edges.player_id
    AND consensus.outcome = edges.outcome
    AND consensus.line IS NOT DISTINCT FROM edges.line
LEFT JOIN market.markets AS markets ON markets.market_key = edges.market_key
LEFT JOIN ref.players AS players ON players.player_id = edges.player_id
LEFT JOIN market.books AS books ON books.book_key = edges.best_book_key;

-- Every book's price in every snapshot, with the book's name and what is known of it: what the Edges
-- page opens a bet on. api.closing_lines is the same for the closing snapshots alone.
CREATE VIEW api.snapshot_quotes AS
SELECT
    snapshots.game_id,
    odds.snapshot_id,
    snapshots.market_set,
    snapshots.snapshot_at,
    odds.book_key,
    books.name AS book_name,
    coalesce(books.is_bettable, FALSE) AS is_bettable,
    coalesce(books.is_sharp, FALSE) AS is_sharp,
    coalesce(books.is_active, FALSE) AS is_active,
    odds.market_key,
    odds.player_id,
    odds.player_name,
    odds.outcome,
    odds.line,
    odds.price_decimal,
    odds.price_american,
    odds.book_updated_at
FROM market.odds AS odds
JOIN market.odds_snapshots AS snapshots ON snapshots.snapshot_id = odds.snapshot_id
LEFT JOIN market.books AS books ON books.book_key = odds.book_key;
