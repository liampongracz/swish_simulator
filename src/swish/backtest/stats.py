"""The baseline's box score lines as a projector, so ``walk`` can score each statistic like any other
projection.

- ``baseline_lines``: each rostered player's points, rebounds, assists, threes, steals, blocks and
  turnovers if he plays: his projected minutes times what he does for each minute (C12).
- ``new_players``: a marker on the rostered players who had played no game of an earlier season, who
  are mostly rookies. Their rates lean on the league's, so they are scored on their own too.
"""

from collections.abc import Iterator, Sequence

from swish.backtest import queries
from swish.backtest.walk import MINUTES, PLAYER_TARGETS, Projection, Projector
from swish.features import Game, Registry, context_from
from swish.features.box_rates import STATS
from swish.features.known import Known
from swish.models import player_lines

# The statistics scored, which the walk and the feature builder name alike.
STAT_TARGETS = tuple(target for target in PLAYER_TARGETS if target != MINUTES)
assert STAT_TARGETS == STATS


def baseline_lines(registry: Registry) -> Projector:
    """The baseline's box score lines under one registry: a projector that gives each statistic of
    each rostered player it has a rate for."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for line in player_lines(context_from(known, registry, game.game_id)):
                for stat, count in line.counts.items():
                    yield Projection(game.game_id, stat, count, line.player_id)

    return project


def new_players(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
    """The rostered players who had played no game of an earlier season in the database, each given
    1. It is a marker for scoring them on, not a number of minutes."""
    for game_id, player_id in known.rows(queries.NEW_PLAYERS, [[game.game_id for game in games]]):
        yield Projection(game_id, MINUTES, 1.0, player_id)
