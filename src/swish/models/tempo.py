"""How long a chance takes and how often it is in transition, from the two teams' tendencies: step
2.3a of the possession model.

The design is in the Possession model tab, under "The draws": the first draw of a chance is how
long it takes, and it starts from both teams' pace (E1). The lineup (F8) moves it through an
optional last argument, from ``swish.models.lineup_pace``. Nothing here moves it yet for the
margin or the time left.

- ``first_chance_seconds``: how long a possession of one team against another takes to the end of
  its first chance. It is the league's seconds, plus what the offense adds to them, plus what the
  defense does, which is how pace (E1) is fitted.
- ``length_scale``: the same over the league's. The simulator draws a chance's length from the
  league's lengths, and this is what it multiplies one by for the two teams on the floor.
- ``length_scales``: the same for many chances at once of one team against another, each with
  what its own five adds, which is how the simulator's loop asks.
- ``runs``: the chance that a possession begun with the ball won in play, after a defensive rebound
  or a steal, is in transition (E2): the league's share, plus the offense's and the defense's
  effects on it.

``tempo`` reads a context's numbers once. A team the context says nothing of is at the league's,
and ``of_the_league`` puts every team there: the reference the teams' own numbers are scored
against.
"""

from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.features.tendencies import DEFENSE, OFFENSE

__all__ = [
    "Tempo",
    "first_chance_seconds",
    "length_scale",
    "length_scales",
    "of_the_league",
    "runs",
    "tempo",
]

# No pair of teams is taken to be faster or slower than the league by more than this, as a share
# of the league's seconds.
_MOST = 0.5
# And no possession won in play is taken to be surer than this to be in transition, or not to be.
_SUREST = 0.99


@dataclass(frozen=True)
class Tempo:
    """What a context says of the game's two teams: the league's seconds to the end of a first
    chance and its share of possessions won in play that are in transition, and each team's own of
    both, on offense and on defense, by the side and the team."""

    league_seconds: float
    league_transition: float
    seconds: dict[tuple[str, int], float]
    transition: dict[tuple[str, int], float]


def _read(context: Context) -> Tempo | None:
    league_seconds = context.number("E1", "league_seconds")
    league_transition = context.number("E2", "league_transition_share")
    if league_seconds is None or league_transition is None or league_seconds <= 0:
        return None
    seconds: dict[tuple[str, int], float] = {}
    transition: dict[tuple[str, int], float] = {}
    for feature_id, names, held in (
        ("E1", {"offense_seconds": OFFENSE, "defense_seconds": DEFENSE}, seconds),
        ("E2", {"offense_transition_share": OFFENSE, "defense_transition_share": DEFENSE}, transition),
    ):
        for value in context.of(feature_id):
            if value.team_id is not None and value.number is not None and value.name in names:
                held[names[value.name], value.team_id] = value.number
    return Tempo(league_seconds, league_transition, seconds, transition)


def tempo(context: Context) -> Tempo | None:
    """What a game's context has of how fast its teams play, read once for the context. None where
    the context has no league number to start from: one built for stage 1, or for a game before
    the league has played one with its play-by-play loaded."""
    return context.once("tempo", lambda: _read(context))


def of_the_league(given: Tempo) -> Tempo:
    """The same with every team at the league's: an average team, whichever it is."""
    return replace(given, seconds={}, transition={})


def first_chance_seconds(
    given: Tempo, offense_team_id: int, defense_team_id: int, more_seconds: float = 0.0
) -> float:
    """How many seconds a possession of one team against the other takes to the end of its first
    chance, on average: the league's, plus what the offense adds and what the defense does.

    ``more_seconds`` is what the five on offense add beyond their team's pace, as
    ``swish.models.lineup_pace.more_seconds`` gives it. Without it the two teams' pace stands
    alone."""
    league = given.league_seconds
    fast = given.seconds.get((OFFENSE, offense_team_id), league) - league
    allowed = given.seconds.get((DEFENSE, defense_team_id), league) - league
    return league + min(max(fast + allowed + more_seconds, -_MOST * league), _MOST * league)


def length_scale(
    given: Tempo, offense_team_id: int, defense_team_id: int, more_seconds: float = 0.0
) -> float:
    """What a chance's length drawn from the league's is multiplied by for one team's offense
    against the other's defense: 1 for two average teams, and under it for a fast pair.
    ``more_seconds`` is as ``first_chance_seconds`` takes it."""
    return first_chance_seconds(given, offense_team_id, defense_team_id, more_seconds) / given.league_seconds


def length_scales(
    given: Tempo, offense_team_id: int, defense_team_id: int, more_seconds: np.ndarray
) -> np.ndarray:
    """``length_scale`` for many chances of one team against the other at once: ``more_seconds``
    has what the five on offense adds for each, and a scale comes back for each. It gives what
    ``length_scale`` gives one at a time, and a test holds it to that."""
    league = given.league_seconds
    fast = given.seconds.get((OFFENSE, offense_team_id), league) - league
    allowed = given.seconds.get((DEFENSE, defense_team_id), league) - league
    apart = np.clip(fast + allowed + np.asarray(more_seconds, dtype=float), -_MOST * league, _MOST * league)
    scales: np.ndarray = (league + apart) / league
    return scales


def runs(given: Tempo, offense_team_id: int, defense_team_id: int) -> float:
    """The chance that a possession one team begins with the ball won in play is in transition
    against the other: the league's share, plus the offense's and the defense's effects on it."""
    league = given.league_transition
    running = given.transition.get((OFFENSE, offense_team_id), league) - league
    allowed = given.transition.get((DEFENSE, defense_team_id), league) - league
    return min(max(league + running + allowed, 1 - _SUREST), _SUREST)
