"""The fouls that aren't on a shot: whether a chance has one, who is charged and who drew it. Step
2.6a of the possession model, the tenth draw.

The design is in the Possession model tab, under "The draws". What was chosen here is in
docs/decisions/2026-12-11-other-fouls.md.

A reach, a hold, a loose-ball foul by the defense, a take foul: each is a personal foul for a
defender, which is what foul trouble counts (``swish.models.foul_trouble``), and in the penalty it
sends the player who drew it to the line. ``other_fouls_of`` reads a context once and lays the
numbers out by place, as ``swish.models.laid_out`` does, and each draw takes arrays of places with
a row for each chance.

- ``foul_chance``: the chance that a chance has such a foul. It starts from the league's fouls
  for each chance. The five on offense move it by the fouls they draw (C6), summed and set
  against five times the league's rate, and the five on defense by those they commit (D7): the
  odds are multiplied by each ratio raised to its feature's weight.
- ``charged``: which of the five defenders is charged, his own rate over the five's sum, and
  ``drawer``: which of the five on offense drew it, the same way.
- ``to_the_line``: given such a foul, the chance that it ends the chance at the line with two
  free throws for the player who drew it. At stage 2 it is one number for every foul: the
  league's chances that ended at the line with no shooting foul over its fouls not on a shot. The
  penalty itself (H3) is stage 3's.
- ``own_foul``: the chance that a chance ends with the offense's own foul and no turnover
  charged, a loose-ball foul by the team with the ball or a flagrant. It is the league's, and
  the simulator charges one of the five on offense, each as likely as another.

- ``offensive_foul``: the chance that a turnover without a steal is the player's own offensive
  foul, a charge among them, which is a personal foul for him. It is his own share of such
  turnovers (D7), counted from the fouls themselves.

A chance that has a foul and doesn't end at the line goes on as it would have: the draws of who
ends it and how are for the chances somebody ended. With every player given the league's rates
both ratios are 1 and the chance is the league's. A player the context has no rate for has the
league's.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.other_fouls import CHARGED_RATE, DRAWN_RATE, LINEUP_WEIGHT, OFFENSIVE_SHARE
from swish.features.shares import OTHER_LINEUP_WEIGHT

__all__ = [
    "PENALTY_FREE_THROWS",
    "OtherFouls",
    "charged",
    "drawer",
    "foul_chance",
    "of_the_league",
    "offensive_foul",
    "other_fouls_of",
    "own_foul",
    "to_the_line",
]

# A foul in the penalty is two free throws.
PENALTY_FREE_THROWS = 2


@dataclass(frozen=True)
class OtherFouls:
    """What the tenth draw reads, for some players, by place: ``drawn`` and ``committed`` have a
    row for each of ``player_ids``, in their order, his rate of drawing a foul not on a shot for
    each chance of his team and of being charged with one for each chance of the opponents.
    ``league_drawn`` and ``league_committed`` are the league's for one player of five. ``fouls``
    is the league's such fouls for each chance, ``at_the_line`` the share of chances that end at
    the line with no shooting foul, and ``own_fouls`` the share that end with the offense's own
    foul. The weights are how much of each five's ratio moves the chance. ``offensive`` is, by
    place, the share of a player's turnovers without a steal that are his offensive fouls, and
    ``league_offensive`` the league's."""

    player_ids: tuple[int, ...]
    drawn: np.ndarray
    committed: np.ndarray
    offensive: np.ndarray
    league_offensive: float
    league_drawn: float
    league_committed: float
    fouls: float
    at_the_line: float
    own_fouls: float
    drawn_weight: float
    committed_weight: float


def other_fouls_of(context: Context, player_ids: Sequence[int]) -> OtherFouls | None:
    """What the context says of the fouls not on a shot, for some players by place. None where it
    has no league rate for them, as before the league has had a chance or with C6 not built: no
    such foul is drawn then."""
    fouls = context.number("C6", "league_other_fouls")
    league_drawn = context.number("C6", "league_other_foul_drawn_rate")
    if fouls is None or league_drawn is None:
        return None
    league_committed = context.number("D7", "league_other_foul_rate")
    if league_committed is None:
        league_committed = fouls / 5
    drawn = {
        value.player_id: value.number
        for value in context.of("C6")
        if value.name == DRAWN_RATE and value.number is not None
    }
    committed = {
        value.player_id: value.number
        for value in context.of("D7")
        if value.name == CHARGED_RATE and value.number is not None
    }
    offensive = {
        value.player_id: value.number
        for value in context.of("D7")
        if value.name == OFFENSIVE_SHARE and value.number is not None
    }
    league_offensive = context.number("D7", "league_offensive_foul_share") or 0.0
    drawn_weight = context.number("C6", LINEUP_WEIGHT)
    committed_weight = context.number("D7", OTHER_LINEUP_WEIGHT)
    return OtherFouls(
        tuple(int(player_id) for player_id in player_ids),
        np.array([drawn.get(int(player_id), league_drawn) for player_id in player_ids], dtype=float),
        np.array([committed.get(int(player_id), league_committed) for player_id in player_ids], dtype=float),
        np.clip([offensive.get(int(player_id), league_offensive) for player_id in player_ids], 0.0, 1.0),
        league_offensive,
        league_drawn,
        league_committed,
        fouls,
        context.number("C6", "league_at_the_line") or 0.0,
        context.number("C6", "league_own_fouls") or 0.0,
        0.0 if drawn_weight is None else drawn_weight,
        0.0 if committed_weight is None else committed_weight,
    )


def of_the_league(given: OtherFouls) -> OtherFouls:
    """The same with every player given the league's rates, which is what a backtest scores the
    players' own against."""
    return OtherFouls(
        given.player_ids,
        np.full(len(given.player_ids), given.league_drawn),
        np.full(len(given.player_ids), given.league_committed),
        np.full(len(given.player_ids), given.league_offensive),
        given.league_offensive,
        given.league_drawn,
        given.league_committed,
        given.fouls,
        given.at_the_line,
        given.own_fouls,
        given.drawn_weight,
        given.committed_weight,
    )


def _log_ratio(rates: np.ndarray, five: np.ndarray, league: float) -> np.ndarray:
    """How often each five does something as a multiple of what five average players do, as a
    log. A five that never does, or a league that never has, moves nothing."""
    if league <= 0:
        return np.zeros(len(five))
    ratio = rates[five].sum(axis=1) / (five.shape[1] * league)
    logged: np.ndarray = np.log(np.where(ratio > 0, ratio, 1.0))
    return logged


def foul_chance(
    given: OtherFouls,
    offense: np.ndarray,
    defense: np.ndarray,
    more_fouls: np.ndarray | float | None = None,
) -> np.ndarray:
    """The chance that each chance has a foul not on a shot. ``offense`` and ``defense`` are n by
    5, the places of the five on each side.

    ``more_fouls`` is what the defending team adds to the log odds of one beyond its defenders'
    rates, one number or one for each chance, as ``swish.models.team_fouls.more_other_fouls``
    gives it. Without it the players' rates stand alone.
    """
    league = min(max(given.fouls, 0.0), 1.0)
    if not 0 < league < 1:
        return np.full(len(offense), league)
    shift = given.drawn_weight * _log_ratio(given.drawn, offense, given.league_drawn)
    shift = shift + given.committed_weight * _log_ratio(given.committed, defense, given.league_committed)
    if more_fouls is not None:
        shift = shift + np.asarray(more_fouls, dtype=float)
    times = np.exp(shift)
    moved: np.ndarray = league * times / (1 - league + league * times)
    return moved


def _among(rates: np.ndarray) -> np.ndarray:
    """Each row's rates as shares of the row, and even shares where the row has none."""
    total = rates.sum(axis=1, keepdims=True)
    shared: np.ndarray = np.where(total > 0, rates / np.where(total > 0, total, 1.0), 1.0 / rates.shape[1])
    return shared


def charged(given: OtherFouls, defense: np.ndarray) -> np.ndarray:
    """Which of the five defenders is charged with a foul not on a shot: n by 5, each row adding
    up to 1."""
    return _among(given.committed[defense])


def drawer(given: OtherFouls, offense: np.ndarray) -> np.ndarray:
    """Which of the five on offense drew it: n by 5, each row adding up to 1."""
    return _among(given.drawn[offense])


def to_the_line(given: OtherFouls) -> float:
    """Given a foul not on a shot, the chance that it ends the chance at the line with
    ``PENALTY_FREE_THROWS`` free throws for the player who drew it."""
    return min(given.at_the_line / given.fouls, 1.0) if given.fouls > 0 else 0.0


def own_foul(given: OtherFouls) -> float:
    """The chance that a chance ends with the offense's own foul and no turnover charged."""
    return min(max(given.own_fouls, 0.0), 1.0)


def offensive_foul(given: OtherFouls, player: np.ndarray) -> np.ndarray:
    """The chance that a turnover without a steal is the player's own offensive foul, for each of
    many turnovers: ``player`` is the place of who was charged with each."""
    return np.asarray(given.offensive[player])
