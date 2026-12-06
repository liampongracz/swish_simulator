-- Each team's possessions in core.team_games, counted from core.possessions. The game loader didn't
-- write them before this, so every game loaded until now had none, and the team anchors (I1, I2) and
-- the home edge (G4), which rate points by possessions, found no game to fit. The loader now counts
-- them whenever it writes a game's events. This fills the games loaded before it.
-- The reasons are in docs/decisions/2026-12-06-counting-team-possessions.md.
UPDATE core.team_games AS line
SET possessions = counted.possessions
FROM (
    SELECT game_id, offense_team_id AS team_id, count(*) AS possessions
    FROM core.possessions
    GROUP BY game_id, offense_team_id
) AS counted
WHERE line.game_id = counted.game_id AND line.team_id = counted.team_id;
