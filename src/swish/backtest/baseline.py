"""The baseline as projectors, so ``walk`` can score it like any other.

For each game they build the game's context through the reader the walk opened, at the walk's
cutoff, and give what the baseline makes of it.

- ``baseline``: the game's margin and total, from the team anchors.
- ``baseline_minutes``: each rostered player's minutes if he plays, scaled to the team's total. It
  starts from his full-strength minutes and the shifts for absent teammates, or, with
  ``full_strength`` off, from his recent minutes.
- ``recent_minutes``: each rostered player's recent minutes as the feature builder gives them (B1),
  which is what step 1.3a's minutes start from. Scoring the two side by side says what the scaling
  adds.
- ``minutes_steps``: the baseline's minutes built up a step at a time, each as a projector.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.walk import MARGIN, MINUTES, TOTAL, Projection, Projector
from swish.common import FeaturesSettings
from swish.features import Game, Registry, context_from, read_registry
from swish.features.known import Known
from swish.models import player_minutes, team_scores

_RECENT, _SHIFTS, _POOL = "B1", "B4", "B5"
# The switch in the registry for position in the prior of a shift.
_POSITION = "position_weight"


def baseline(registry: Registry) -> Projector:
    """The baseline under one registry: a projector that gives each game's margin and total."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            scores = team_scores(context_from(known, registry, game.game_id))
            if scores is not None:
                yield Projection(game.game_id, MARGIN, scores.margin)
                yield Projection(game.game_id, TOTAL, scores.total)

    return project


def baseline_minutes(registry: Registry, *, full_strength: bool = True) -> Projector:
    """The baseline's minutes under one registry: a projector that gives each rostered player's.
    With ``full_strength`` off it gives step 1.3a's: his recent minutes, scaled."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            for player in player_minutes(context, full_strength=full_strength):
                yield Projection(game.game_id, MINUTES, player.minutes, player.player_id)

    return project


def recent_minutes(registry: Registry) -> Projector:
    """Each rostered player's recent minutes, as they are before the baseline scales them."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_RECENT):
                if value.name == "minutes" and value.number is not None:
                    yield Projection(game.game_id, MINUTES, value.number, value.player_id)

    return project


def minutes_steps(features: FeaturesSettings) -> list[tuple[str, Projector]]:
    """The baseline's minutes built up a step at a time, each with the words it is shown by.

    - Recent minutes as they are.
    - Those scaled to the team's total under each player's ceiling, which is step 1.3a.
    - With the shifts: from full-strength minutes and the shifts for teammates who may sit, which
      is step 1.3b. It is the registry with position taken out of the prior of a shift, and with
      no pool by position.
    - With position: position is in the prior of a shift, and there is still no pool. It is the
      first half of step 1.3c.
    - The baseline: the registry as it is, which with the pool by position is the second half.

    A step the registry doesn't use is left out, since it is then the same as the step after it.
    Scoring each step against the one before says what each adds.
    """
    registry = read_registry(features)
    found = [
        ("recent minutes", recent_minutes(registry)),
        ("scaled minutes", baseline_minutes(registry, full_strength=False)),
    ]
    entries = dict(features.features)
    shifts, pool = entries.get(_SHIFTS), entries.get(_POOL)
    by_position = shifts is not None and shifts.status != "dropped" and shifts.tuned.get(_POSITION, 0) != 0
    pooled = pool is not None and pool.status != "dropped"
    if pool is not None:
        entries[_POOL] = pool.model_copy(update={"status": "dropped"})
    unpooled = features.model_copy(update={"features": dict(entries)})
    if by_position and shifts is not None:
        entries[_SHIFTS] = shifts.model_copy(update={"tuned": shifts.tuned | {_POSITION: 0.0}})
        plain = read_registry(features.model_copy(update={"features": entries}))
        found.append(("with the shifts", baseline_minutes(plain)))
    if pooled:
        name = "with position" if by_position else "with the shifts"
        found.append((name, baseline_minutes(read_registry(unpooled))))
    found.append(("the baseline", baseline_minutes(registry)))
    return found
