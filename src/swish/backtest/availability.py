"""Who plays, as projectors, so ``walk`` can score the chance of playing like any other projection.

For each game they build the game's context through the reader the walk opened, at the walk's
cutoff, and give a probability for every player on either roster: that he is available, which is
that he plays or sits by the coach's decision.

- ``chance_of_playing``: the feature builder's chance for the player (A2).
- ``league_rate``: one rate for everybody, the league's over every player whatever his status. It is
  the naive reference the chance of playing has to beat.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.walk import AVAILABLE, Projection, Projector
from swish.features import Game, Registry, context_from
from swish.features.known import Known

_CHANCE = "A2"


def chance_of_playing(registry: Registry) -> Projector:
    """The chance of playing under one registry: a projector that gives each rostered player's."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_CHANCE):
                if value.name == "chance" and value.number is not None:
                    yield Projection(game.game_id, AVAILABLE, value.number, value.player_id)

    return project


def league_rate(registry: Registry) -> Projector:
    """The league's one rate of being available, given to every rostered player alike."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            rate = context.number(_CHANCE, "league_chance")
            if rate is None:
                continue
            for value in context.of(_CHANCE):
                if value.name == "chance":
                    yield Projection(game.game_id, AVAILABLE, rate, value.player_id)

    return project
