"""The baseline's box score lines as a projector, so ``walk`` can score each statistic like any other
projection.

- ``baseline_lines``: each rostered player's points, rebounds, assists, threes, steals, blocks and
  turnovers if he plays: his projected minutes times what he does for each minute (C12).
- ``line_steps``: the lines built up a prior at a time, each as a projector: first with every
  player pulled toward the league's rate, then with each prior of step 1.5b the registry uses.
- ``new_players``: a marker on the rostered players who had played no game of an earlier season, who
  are mostly rookies. Their rates lean on the priors, so they are scored on their own too.
"""

from collections.abc import Iterator, Sequence

from swish.backtest import queries
from swish.backtest.walk import MINUTES, PLAYER_TARGETS, Projection, Projector
from swish.common import FeaturesSettings
from swish.features import Game, Registry, context_from, read_registry
from swish.features.box_rates import AGE_PRIOR, ROLE_PRIOR, SIZE_PRIOR, SLOT_PRIOR, STATS
from swish.features.known import Known
from swish.models import player_lines

# The statistics scored, which the walk and the feature builder name alike.
STAT_TARGETS = tuple(target for target in PLAYER_TARGETS if target != MINUTES)
assert STAT_TARGETS == STATS
# The priors of step 1.5b in the order they are added, each with the words its step is shown by, the
# feature whose entry switches it on, and the switch.
PRIOR_STEPS = (
    ("draft slot", "C12", SLOT_PRIOR),
    ("size", "C12", SIZE_PRIOR),
    ("age", "C12", AGE_PRIOR),
    ("role", "C12", ROLE_PRIOR),
)
# The words for the lines with none of those priors: every player pulled toward the league's rate.
LEAGUE_PRIOR = "league prior"


def baseline_lines(registry: Registry) -> Projector:
    """The baseline's box score lines under one registry: a projector that gives each statistic of
    each rostered player it has a rate for."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for line in player_lines(context_from(known, registry, game.game_id)):
                for stat, count in line.counts.items():
                    yield Projection(game.game_id, stat, count, line.player_id)

    return project


def line_steps(features: FeaturesSettings, last: str) -> list[tuple[str, Projector]]:
    """The baseline's box score lines built up a prior at a time, each with the words it is shown by.

    The first step pulls every player toward the league's rate, and each step after it switches on
    one prior of step 1.5b that the registry uses, in the order of ``PRIOR_STEPS``. The last step is
    the registry as it is, and is shown as ``last``. Where the registry uses none of them it is the
    only step.
    """
    entries = dict(features.features)
    added = [
        (name, feature_id, switch)
        for name, feature_id, switch in PRIOR_STEPS
        if feature_id in entries
        and entries[feature_id].status != "dropped"
        and entries[feature_id].tuned.get(switch, 0) != 0
    ]
    # The registry before each prior: from the registry as it is, each switched off in turn, the last
    # one first.
    before = [entries]
    for _, feature_id, switch in reversed(added):
        entry = before[0][feature_id]
        off = {feature_id: entry.model_copy(update={"tuned": entry.tuned | {switch: 0.0}})}
        before.insert(0, before[0] | off)
    names = [LEAGUE_PRIOR, *(name for name, _, _ in added)]
    names[-1] = last
    return [
        (name, baseline_lines(read_registry(features.model_copy(update={"features": changed}))))
        for name, changed in zip(names, before, strict=True)
    ]


def new_players(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
    """The rostered players who had played no game of an earlier season in the database and have
    no totals of one on file, each given 1. It is a marker for scoring them on, not a number of
    minutes."""
    for game_id, player_id in known.rows(queries.NEW_PLAYERS, [[game.game_id for game in games]]):
        yield Projection(game_id, MINUTES, 1.0, player_id)
