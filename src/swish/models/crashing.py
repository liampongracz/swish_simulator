"""How much more often a rebounded miss goes to the offense than the ten players' shares give, from
the two teams' own tendencies: the first part of step 2.3b of the possession model.

The design is in the Features tab, under "E. Team tendencies": crashing the glass (E3) is a
team's offensive rebound rate beyond what its players' rebounding explains, and the rate its
defense allows beyond its players. The choices it left open are in
docs/decisions/2026-12-11-crashing-the-glass.md.

- ``more_offensive``: what is added to the log odds that a rebounded miss of one team against
  another goes to the offense, on top of what the players' shares give. It is the offense's effect
  plus the defense's, each against the league's, times the feature's weight, so two average teams
  add nothing.
- ``to_the_offense``: a chance moved by that much in log odds.

``crashing`` reads a context's numbers once. A team the context says nothing of adds nothing, and
``of_the_league`` puts every team there: the players' shares alone, which is the reference the
teams' own numbers are scored against. The rebound draws take what ``more_offensive`` gives as
their last argument: ``swish.models.laid_out.rebound`` and ``swish.models.shares.rebound``.
"""

import math
from dataclasses import dataclass, replace

from swish.features import Context
from swish.features.tendencies import DEFENSE, OFFENSE

__all__ = ["Crashing", "crashing", "more_offensive", "of_the_league", "to_the_offense"]

# No pair of teams is taken to move the log odds of an offensive rebound by more than this.
_MOST = 1.0


@dataclass(frozen=True)
class Crashing:
    """What a context says of the game's two teams: how much of a team's effect is used, what the
    players' shares leave over across the league, and each team's own, on offense and on defense,
    by the side and the team. Each but the weight is in log odds."""

    weight: float
    league: float
    beyond: dict[tuple[str, int], float]


def _read(context: Context) -> Crashing | None:
    weight = context.number("E3", "weight")
    league = context.number("E3", "league_rebounds_beyond")
    if weight is None or league is None:
        return None
    names = {"offense_rebounds_beyond": OFFENSE, "defense_rebounds_beyond": DEFENSE}
    beyond: dict[tuple[str, int], float] = {}
    for value in context.of("E3"):
        if value.team_id is not None and value.number is not None and value.name in names:
            beyond[names[value.name], value.team_id] = value.number
    return Crashing(weight, league, beyond)


def crashing(context: Context) -> Crashing | None:
    """What a game's context has of its teams' rebounding beyond their players, read once for the
    context. None where the context has no league number: one built for stage 1 or without E3, or
    for a game before the league has rebounded a miss."""
    return context.once("crashing the glass", lambda: _read(context))


def of_the_league(given: Crashing) -> Crashing:
    """The same with every team at the league's: an average team, whichever it is."""
    return replace(given, beyond={})


def more_offensive(given: Crashing, offense_team_id: int, defense_team_id: int) -> float:
    """What one team's offense against the other's defense adds to the log odds that a rebounded
    miss goes to the offense, on top of what the ten players' shares give."""
    league = given.league
    crashes = given.beyond.get((OFFENSE, offense_team_id), league) - league
    allowed = given.beyond.get((DEFENSE, defense_team_id), league) - league
    return min(max(given.weight * (crashes + allowed), -_MOST), _MOST)


def to_the_offense(chance: float, more: float) -> float:
    """A chance that a rebounded miss goes to the offense, moved by ``more`` in log odds. A chance
    of 0 or 1 stays where it is."""
    if not 0.0 < chance < 1.0:
        return chance
    return 1.0 / (1.0 + (1.0 - chance) / chance * math.exp(-more))
