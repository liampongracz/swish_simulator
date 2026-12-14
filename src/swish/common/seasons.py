"""The seasons held back from development."""

__all__ = ["HOLDOUT_SEASON"]

# The season held back, by the year it starts in. It confirms a finished stage and is never used to
# tune or to choose, so whatever plays or scores its games refuses them unless it is told the stage
# is finished. When 2026-27 is complete it becomes the holdout, and this one joins development.
HOLDOUT_SEASON = 2025
