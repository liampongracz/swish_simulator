"""Step 2.1e scored: tonight's minutes for the kind of game and what the season has at stake.

The design's scorecard for step 2.1e is the minutes error in the playoffs and late in the season.
Each player's minutes if he plays are projected twice for every finished game of a stretch: stage
1's, and stage 1's moved by ``swish.models.depth`` for the kind of game (B11, G7) and the season's
phase (G6), which are what a team's templates are fitted to. Each is set against the minutes of
those who played, and the two are compared on the same rows.

Each projection is marked with the reason its minutes moved, so the scores are given for each:

- ``POSTSEASON``: a playoff or play-in game, where they tighten;
- ``NOTHING_TO_PLAY_FOR``: a regular season game of a team out of contention, settled or far
  behind, where they ease;
- ``AS_THEY_WERE``: every other game, where they don't move.

What was chosen here is in docs/decisions/2026-12-13-the-kind-of-game.md.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.draws import only
from swish.backtest.walk import MINUTES, Projection, Projector
from swish.common import FeaturesSettings
from swish.features import Game, Registry, context_from, read_registry
from swish.features.known import Known
from swish.models import player_minutes
from swish.models.depth import power_of, reshaped

__all__ = ["AS_THEY_WERE", "NOTHING_TO_PLAY_FOR", "POSTSEASON", "depth_registry", "tonight_minutes"]

POSTSEASON, NOTHING_TO_PLAY_FOR, AS_THEY_WERE = "postseason", "nothing to play for", "as they were"
# The features the minutes are moved by, beside stage 1's.
DEPTH_FEATURES = ("B11", "G6", "G7")
_POSTSEASON_KINDS = ("playoffs", "play_in")
STAGE = 2


def depth_registry(features: FeaturesSettings) -> Registry:
    """The registry with stage 1's features and the three the minutes are moved by, and nothing else
    of stage 2. The feature set it names is its own."""
    kept = [
        feature_id
        for feature_id, entry in features.features.items()
        if (entry.stage == 1 or feature_id in DEPTH_FEATURES) and entry.status != "dropped"
    ]
    return read_registry(only(features, kept))


def tonight_minutes(registry: Registry, *, moved: bool = True) -> Projector:
    """Each rostered player's minutes if he plays, as a team's templates are fitted to them: stage
    1's moved for the kind of game and the season's phase, or with ``moved`` off stage 1's as they
    are. Each is marked with the reason its team's minutes moved, or would have."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id, stage=STAGE)
            players = player_minutes(context)
            for team_id in (game.home_team_id, game.away_team_id):
                mine = [one for one in players if one.team_id == team_id]
                power = power_of(context, team_id)
                if game.season_type in _POSTSEASON_KINDS:
                    group = POSTSEASON
                elif power != 1.0:
                    group = NOTHING_TO_PLAY_FOR
                else:
                    group = AS_THEY_WERE
                minutes = {one.player_id: one.minutes for one in mine}
                if moved:
                    minutes = reshaped(minutes, {one.player_id: one.chance for one in mine}, power)
                for player_id, number in minutes.items():
                    yield Projection(game.game_id, MINUTES, number, player_id, group, team_id)

    return project
