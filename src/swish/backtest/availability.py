"""Who plays, as projectors, so ``walk`` can score the chance of playing like any other projection.

For each game they build the game's context through the reader the walk opened, at the walk's
cutoff, and give a probability for every player on either roster: that he is available, which is
that he plays or sits by the coach's decision.

- ``chance_of_playing``: the model's chance for the player, which is the feature builder's (A2)
  until his team's posted lineup names him (A5), with his injury status put on it as its group, so
  the scores can be shown by status.
- ``league_rate``: one rate for everybody, the league's over every player whatever his status. It is
  the naive reference the chance of playing has to beat.

- ``regulars``: the chance of playing of each team's regulars alone, for setting the number a team
  was missing against the number the chances gave.

``steps`` gives the chance of playing built up a group at a time, so each group can be scored
against the model without it. For the pre-tip run the posted lineup is its last step.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.backtest.errors import BacktestError
from swish.backtest.walk import AVAILABLE, Projection, Projector
from swish.common import FeatureSettings, FeaturesSettings
from swish.features import Context, Game, Registry, context_from, read_registry
from swish.features.availability import HISTORY, HOURS, PLAYER, REASON, REST, TEAM
from swish.features.known import Known
from swish.features.minutes import REGULAR_MINUTES
from swish.models import chances_of_playing

_STATUS, _CHANCE, _REST, _POSTED = "A1", "A2", "A4", "A5"
# The fit's groups, in the order they are added, each with its switch in the registry and the words it
# is shown by.
GROUPS = (
    (REASON, "with the reason"),
    (HOURS, "with the hours"),
    (HISTORY, "with the history"),
    (TEAM, "with the team"),
    (PLAYER, "with the player"),
    (REST, "with rest"),
)
BY_STATUS = "by status"
WITH_THE_LINEUP = "with the lineup"


@dataclass(frozen=True)
class Step:
    """The chance of playing with some of its groups in use: its name, and the registry that builds
    it."""

    name: str
    registry: Registry


def steps(features: FeaturesSettings, *, posted: bool = False) -> list[Step]:
    """The chance of playing built up a group at a time, each step as a registry.

    The first is the status's rate alone. Each step after adds one group the registry has in use, in
    the order of ``GROUPS``. A group the registry leaves out is left out of every step. Scoring each
    step against the one before says what each group adds.

    With ``posted``, which is for the pre-tip run, the steps before the last are without the posted
    lineup (A5), and the last adds it. Without it every step has the posted lineup, which says
    little at an earlier cutoff. Either way the last step is the registry's own.

    Raises BacktestError if the registry doesn't build the chance of playing.
    """
    entry = features.features.get(_CHANCE)
    if entry is None or entry.status == "dropped":
        raise BacktestError(f"The registry builds no feature {_CHANCE}, the chance of playing.")
    lineup = features.features.get(_POSTED)
    if posted and lineup is not None and lineup.status != "dropped":
        dropped = lineup.model_copy(update={"status": "dropped"})
        before = features.model_copy(update={"features": features.features | {_POSTED: dropped}})
    else:
        before = features
    used = {switch: 0.0 for switch, _ in GROUPS}
    found = [Step(BY_STATUS, _with(before, entry, used))]
    for switch, name in GROUPS:
        if entry.tuned[switch] != 0:
            used = used | {switch: entry.tuned[switch]}
            found.append(Step(name, _with(before, entry, used)))
    if before is not features:
        found.append(Step(WITH_THE_LINEUP, read_registry(features)))
    return found


def _with(features: FeaturesSettings, entry: FeatureSettings, switches: dict[str, float]) -> Registry:
    changed = entry.model_copy(update={"tuned": entry.tuned | switches})
    return read_registry(features.model_copy(update={"features": features.features | {_CHANCE: changed}}))


def _chances(context: Context) -> list[tuple[int | None, float]]:
    """The chance of playing of each player the feature builder has one for. They are the players
    on the two rosters, so a registry with the posted lineup and one without score the same ones."""
    final = chances_of_playing(context)
    return [
        (value.player_id, final.get(value.player_id or 0, value.number))
        for value in context.of(_CHANCE)
        if value.name == "chance" and value.number is not None
    ]


def chance_of_playing(registry: Registry) -> Projector:
    """The chance of playing under one registry: a projector that gives each rostered player's."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            status = {value.player_id: value.text for value in context.of(_STATUS) if value.name == "status"}
            for player_id, chance in _chances(context):
                yield Projection(game.game_id, AVAILABLE, chance, player_id, status.get(player_id))

    return project


def regulars(registry: Registry) -> Projector:
    """The chance of playing of the regulars alone: the players who had averaged ``REGULAR_MINUTES``
    or more in the season's games they played. A player who hasn't played this season isn't one."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            usual = {
                value.player_id: value.number for value in context.of(_REST) if value.name == "usual_minutes"
            }
            for player_id, chance in _chances(context):
                if (usual.get(player_id) or 0.0) >= REGULAR_MINUTES:
                    yield Projection(game.game_id, AVAILABLE, chance, player_id)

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
