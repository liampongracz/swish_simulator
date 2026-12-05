"""Who plays, as projectors, so ``walk`` can score the chance of playing like any other projection.

For each game they build the game's context through the reader the walk opened, at the walk's
cutoff, and give a probability for every player on either roster: that he is available, which is
that he plays or sits by the coach's decision.

- ``chance_of_playing``: the feature builder's chance for the player (A2), with his injury status
  put on it as its group, so the scores can be shown by status.
- ``league_rate``: one rate for everybody, the league's over every player whatever his status. It is
  the naive reference the chance of playing has to beat.

``steps`` gives the chance of playing built up a group of terms at a time, so each group can be
scored against the model without it.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.backtest.errors import BacktestError
from swish.backtest.walk import AVAILABLE, Projection, Projector
from swish.common import FeatureSettings, FeaturesSettings
from swish.features import Game, Registry, context_from, read_registry
from swish.features.availability import HISTORY, HOURS, REASON
from swish.features.known import Known

_STATUS, _CHANCE = "A1", "A2"
# The regression's groups of terms, in the order they are added, each with its switch in the registry
# and the words it is shown by.
GROUPS = ((REASON, "with the reason"), (HOURS, "with the hours"), (HISTORY, "with the history"))
BY_STATUS = "by status"


@dataclass(frozen=True)
class Step:
    """The chance of playing with some of its groups of terms in use: its name, and the registry that
    builds it."""

    name: str
    registry: Registry


def steps(features: FeaturesSettings) -> list[Step]:
    """The chance of playing built up a group of terms at a time, each step as a registry.

    The first is the status's rate alone. Each step after adds one group the registry has in use, in
    the order of ``GROUPS``, so the last is the registry's own. A group the registry leaves out is
    left out of every step. Scoring each step against the one before says what each group adds.

    Raises BacktestError if the registry doesn't build the chance of playing.
    """
    entry = features.features.get(_CHANCE)
    if entry is None or entry.status == "dropped":
        raise BacktestError(f"The registry builds no feature {_CHANCE}, the chance of playing.")
    used = {switch: 0.0 for switch, _ in GROUPS}
    found = [Step(BY_STATUS, _with(features, entry, used))]
    for switch, name in GROUPS:
        if entry.tuned[switch] != 0:
            used = used | {switch: entry.tuned[switch]}
            found.append(Step(name, _with(features, entry, used)))
    return found


def _with(features: FeaturesSettings, entry: FeatureSettings, switches: dict[str, float]) -> Registry:
    changed = entry.model_copy(update={"tuned": entry.tuned | switches})
    return read_registry(features.model_copy(update={"features": features.features | {_CHANCE: changed}}))


def chance_of_playing(registry: Registry) -> Projector:
    """The chance of playing under one registry: a projector that gives each rostered player's."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            status = {value.player_id: value.text for value in context.of(_STATUS) if value.name == "status"}
            for value in context.of(_CHANCE):
                if value.name == "chance" and value.number is not None:
                    yield Projection(
                        game.game_id, AVAILABLE, value.number, value.player_id, status.get(value.player_id)
                    )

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
