"""The baseline as a projector, so ``walk`` can score it like any other.

For each game it builds the game's context through the reader the walk opened, at the walk's cutoff,
and gives what the baseline makes of it. So far that is the game's margin and total, from the team
anchors.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.walk import MARGIN, TOTAL, Projection, Projector
from swish.features import Game, Registry, context_from
from swish.features.known import Known
from swish.models import team_scores


def baseline(registry: Registry) -> Projector:
    """The baseline under one registry: a projector that gives each game's margin and total."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            scores = team_scores(context_from(known, registry, game.game_id))
            if scores is not None:
                yield Projection(game.game_id, MARGIN, scores.margin)
                yield Projection(game.game_id, TOTAL, scores.total)

    return project
