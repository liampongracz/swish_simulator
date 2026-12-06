"""The baseline, minutes and possession models: fitting and loading.

So far the baseline's first parts: a game's two scores from the team anchors, and each player's
minutes from his recent minutes, scaled to the team's total.
"""

from swish.models.baseline import PlayerMinutes, TeamScores, player_minutes, scale_to, team_scores

__all__ = ["PlayerMinutes", "TeamScores", "player_minutes", "scale_to", "team_scores"]
