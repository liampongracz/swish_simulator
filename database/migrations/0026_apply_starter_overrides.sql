-- The starter override, which says that a player starts or comes off the bench. The models read it from
-- step 4 on, so api.overrides_asof, the one rule for which overrides apply, has to say the same as the
-- feature builder does. What was chosen is in docs/decisions/2026-12-22-the-starter-override.md.
--
-- The macro is migration 0025's with two things added:
--
-- - A starter override says 1 for starts or 0 for comes off the bench. Any other value is passed over
--   before the row that stands is picked, as a chance outside 0 to 1 is.
-- - It is overtaken once the player's team confirms its five, or changes the five it confirmed, after
--   the entry. A confirmed five settles every place, so it counts whether or not it names the player.
--   A chance of playing is overtaken as before, by what the file says of the player himself.
CREATE OR REPLACE MACRO api.overrides_asof(p_game_id, p_cutoff_at) AS TABLE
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
            WHEN 'starter' THEN coalesce(saved.value IN (0, 1), FALSE)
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
        lineups.team_id, lineups.player_id, lineups.known_at, lineups.is_active,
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
),
fives AS (
    SELECT
        team_id, known_at,
        list(player_id ORDER BY player_id) FILTER (WHERE is_confirmed_starter) AS five
    FROM said
    GROUP BY team_id, known_at
),
five_changes AS (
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
    FROM five_changes
    GROUP BY team_id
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
    CASE standing.override_type
        WHEN 'availability'
            THEN coalesce(posted.says_something AND posted.changed_at > standing.entered_at, FALSE)
        WHEN 'starter'
            THEN coalesce(settled.is_confirmed AND settled.changed_at > standing.entered_at, FALSE)
        ELSE FALSE
    END AS is_overtaken
FROM standing
LEFT JOIN posted ON posted.player_id = standing.player_id
LEFT JOIN settled ON settled.team_id = standing.team_id;
