"""Every SQL statement of the overrides component. Which overrides apply to a game at a cutoff is
stated in one place, the macro ``api.overrides_asof`` (migration 0025), and is only called here."""

# The columns of model.overrides, in the order of ``swish.overrides.types.Override``.
COLUMNS = (
    "override_id", "game_id", "team_id", "player_id", "override_type", "value", "value_text", "reason",
    "entered_at", "expires_at", "is_active", "withdrawn_at", "source", "is_draft",
)  # fmt: skip
_COLUMNS = ", ".join(COLUMNS)

NEXT_ID = "SELECT coalesce(max(override_id), 0) + 1 FROM model.overrides"

INSERT = f"INSERT INTO model.overrides ({_COLUMNS}) VALUES ({', '.join('?' for _ in COLUMNS)})"

ONE = f"SELECT {_COLUMNS} FROM model.overrides WHERE override_id = ?"

# The saved overrides that a new entry takes the place of: the same player or team, the same game or
# none, and the same type.
SAME_SUBJECT = f"""
    SELECT {_COLUMNS}
    FROM model.overrides
    WHERE is_active AND NOT is_draft
      AND player_id IS NOT DISTINCT FROM $1
      AND team_id IS NOT DISTINCT FROM $2
      AND game_id IS NOT DISTINCT FROM $3
      AND override_type = $4
      AND expires_at > $5
    ORDER BY override_id
"""

# A saved row is never edited but for this: the moment it stopped applying is stamped on it.
WITHDRAW = "UPDATE model.overrides SET withdrawn_at = ?, is_active = FALSE WHERE override_id = ?"

# The drafts among some overrides that are still to be saved or dropped.
OPEN_DRAFTS = f"""
    SELECT {_COLUMNS}
    FROM model.overrides
    WHERE is_draft AND is_active AND list_contains(?::BIGINT[], override_id)
    ORDER BY override_id
"""

GAME = "SELECT status, tip_at, home_team_id, away_team_id FROM core.games WHERE game_id = ?"

TEAM = "SELECT abbreviation FROM ref.teams WHERE team_id = ?"

PLAYER = "SELECT full_name FROM ref.players WHERE player_id = ?"

# The team whose roster has the player, as it is known at a moment.
TEAM_OF_PLAYER = """
    SELECT team_id
    FROM ref.rosters
    WHERE player_id = $1 AND known_at <= $2 AND (end_known_at IS NULL OR end_known_at > $2)
    ORDER BY known_at DESC, team_id
    LIMIT 1
"""

# The games of a team that haven't tipped at a moment and that tip by another, or the one named.
GAMES_AHEAD = """
    SELECT
        games.game_id, games.tip_at, games.home_team_id, games.away_team_id,
        coalesce(away.abbreviation, CAST(games.away_team_id AS VARCHAR)) || ' @ '
            || coalesce(home.abbreviation, CAST(games.home_team_id AS VARCHAR)) AS matchup
    FROM core.games AS games
    LEFT JOIN ref.teams AS home ON home.team_id = games.home_team_id
    LEFT JOIN ref.teams AS away ON away.team_id = games.away_team_id
    WHERE games.status = 'scheduled'
      AND games.tip_at > $1
      AND games.tip_at <= $2
      AND $3 IN (games.home_team_id, games.away_team_id)
      AND ($4 IS NULL OR games.game_id = $4)
    ORDER BY games.tip_at, games.game_id
"""

# The saved overrides that apply to a game at a cutoff, in the order of
# ``swish.overrides.types.ActiveOverride``.
ASOF = """
    SELECT
        override_id, game_id, team_id, player_id, override_type, value, value_text, reason, source,
        entered_at, expires_at, affects_model, is_overtaken
    FROM api.overrides_asof(?, ?)
    ORDER BY team_id, player_id NULLS FIRST, override_type
"""

# The saved overrides that haven't been withdrawn and haven't ended.
IN_FORCE = f"""
    SELECT {_COLUMNS}
    FROM model.overrides
    WHERE is_active AND NOT is_draft AND entered_at <= $1 AND expires_at > $1
    ORDER BY override_id
"""

# What the newest injury report says of a player for a game, as it stood at a moment. No row where that
# report doesn't name him. The newest is the last one that lists any game of the game's date, as the
# feature builder and ``api.slate_games`` have it: a game with nobody left to list isn't in it at all, and
# the last report that did list the game would still have him as he was.
REPORTED_STATUS = """
    SELECT status
    FROM pregame.injury_reports
    WHERE game_id = $1 AND player_id = $2 AND report_at = (
        SELECT max(reports.report_at)
        FROM core.games AS target
        JOIN core.games AS same_day ON same_day.game_date = target.game_date
        JOIN pregame.injury_reports AS reports ON reports.game_id = same_day.game_id
        WHERE target.game_id = $1 AND reports.report_at <= $3
    )
"""
