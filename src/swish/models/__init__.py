"""The baseline, minutes and possession models: fitting and loading.

So far the baseline's first part: a game's two scores from the team anchors.
"""

from swish.models.baseline import TeamScores, team_scores

__all__ = ["TeamScores", "team_scores"]
