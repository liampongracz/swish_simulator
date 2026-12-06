"""The baseline as projectors, so ``walk`` can score it like any other.

For each game they build the game's context through the reader the walk opened, at the walk's
cutoff, and give what the baseline makes of it.

- ``baseline``: the game's margin and total, from the team anchors.
- ``baseline_minutes``: each rostered player's minutes if he plays, scaled to the team's total. It
  starts from his full-strength minutes and the shifts for absent teammates, or, with
  ``full_strength`` off, from his recent minutes.
- ``recent_minutes``: each rostered player's recent minutes as the feature builder gives them (B1),
  which is what the baseline's minutes start from. Scoring the two side by side says what the
  scaling adds.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.walk import MARGIN, MINUTES, TOTAL, Projection, Projector
from swish.features import Game, Registry, context_from
from swish.features.known import Known
from swish.models import player_minutes, team_scores

_RECENT = "B1"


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
