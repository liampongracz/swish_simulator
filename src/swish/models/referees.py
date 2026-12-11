"""How much more often a foul is called under tonight's crew than the teams and the players on the
floor would draw: step 2.6a of the possession model, for the referees.

The design is in the Features tab, under "G. Game context": the referee crew (G5) is each
official's fouls relative to what the teams would draw, combined for the three, and it moves the
shooting foul and the fouls that aren't on a shot. The choices it left open are in
docs/decisions/2026-12-11-the-referee-crew.md.

- ``more_shooting_fouls``: what the crew adds to the log odds that a try draws a shooting foul.
- ``more_other_fouls``: the same for the chance that a chance has a foul that isn't on a shot.

Each is the crew's value times the feature's weight, the same for both teams, and it goes on top
of what the defending team adds (``swish.models.team_fouls``): the draws take the sum of the two
as their last argument. ``crew`` reads a context's numbers once. A game whose crew wasn't known
adds nothing.
"""

from dataclasses import dataclass

from swish.features import Context

__all__ = ["Crew", "crew", "more_other_fouls", "more_shooting_fouls"]

# No crew is taken to move the log odds of a foul by more than this.
_MOST = 0.5


@dataclass(frozen=True)
class Crew:
    """What a context says of the game's crew: how much of its value is used, and what its
    officials add to the log odds of each kind of foul, 0 where the feature has no number."""

    weight: float
    shooting: float
    other: float


def _read(context: Context) -> Crew | None:
    weight = context.number("G5", "weight")
    shooting = context.number("G5", "crew_shooting_fouls")
    other = context.number("G5", "crew_other_fouls")
    if weight is None or (shooting is None and other is None):
        return None
    return Crew(weight, shooting or 0.0, other or 0.0)


def crew(context: Context) -> Crew | None:
    """What a game's context has of its crew, read once for the context. None where it has no
    value for the crew: a context built for stage 1 or without G5, a game whose crew wasn't known
    at the cutoff, or one before the league has had a foul."""
    return context.once("the referee crew", lambda: _read(context))


def _more(weight: float, added: float) -> float:
    return min(max(weight * added, -_MOST), _MOST)


def more_shooting_fouls(given: Crew) -> float:
    """What the crew adds to the log odds that a try draws a shooting foul, on top of what the
    shooter's rate, the five defenders' rates and the defending team give."""
    return _more(given.weight, given.shooting)


def more_other_fouls(given: Crew) -> float:
    """What the crew adds to the log odds that a chance has a foul that isn't on a shot, on top of
    what the two fives' rates and the defending team give."""
    return _more(given.weight, given.other)
