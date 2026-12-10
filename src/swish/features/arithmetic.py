"""The arithmetic every rate shares: recency weights, shrinkage toward a prior, the effective sample
size, layered priors and the garbage-time rule.

A feature counts what happened in each of a player's or a team's games, and this module turns the
counts into an estimate with its uncertainty. The design is in the Features tab, under "How every
feature is built". The choices it left open are in docs/decisions/2026-12-05-the-shared-arithmetic.md.

**The pieces, in the order a feature uses them:**

1. ``games_ago`` gives each past game an age: how many of the subject's own games have come since, with
   each offseason between counted as extra games.
2. ``recency_weights`` turns ages into weights that halve every half-life.
3. ``tally`` adds a game's successes and opportunities up under those weights.
4. ``shrink`` pulls the tally's rate toward a prior, by the design's formula:
   (successes + k x prior) / (opportunities + k). It gives an ``Estimate``: the rate, and the
   effective number of opportunities behind it.
5. ``layered`` does that through several layers, each one's estimate the prior of the next.

Nothing here reads a database, a file or a clock. Every sum is ``math.fsum``, which gives the same
answer whatever order the games come in, so a context's hash can't depend on the order of a
statement's rows.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from swish.features.errors import FeatureError

# The length of a game without overtime, in seconds.
REGULATION_SECONDS = 4 * 12 * 60
# The design's starting rule for garbage time: a margin of 20 or more with under 8 minutes left.
GARBAGE_TIME_MARGIN = 20
GARBAGE_TIME_SECONDS_LEFT = 8 * 60


@dataclass(frozen=True)
class Tally:
    """What happened over some games, added up under weights.

    ``successes`` is the sum of weight x successes and ``opportunities`` the sum of weight x
    opportunities. ``squares`` is the sum of weight squared x opportunities, which says how unevenly
    the weight is spread: it is what the effective sample size is worked out from.
    """

    successes: float
    opportunities: float
    squares: float

    @property
    def rate(self) -> float | None:
        """Successes per opportunity, or None with no opportunities."""
        return self.successes / self.opportunities if self.opportunities > 0 else None

    @property
    def sample(self) -> float:
        """The effective number of opportunities: how many, counted evenly, would say as much. It is
        the opportunities themselves when every weight is 1, and fewer the more the weights differ."""
        return self.opportunities**2 / self.squares if self.squares > 0 else 0.0


NOTHING = Tally(0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Estimate:
    """A rate and the effective number of opportunities behind it, the prior's k among them.

    The simulator draws a player's true rate for a game from the range the two give, so an estimate on
    a thin sample has a wide range.
    """

    rate: float
    sample: float


def games_ago(seasons: Sequence[int], season: int, offseason_games: float = 0.0) -> list[float]:
    """The age of each of a subject's past games, for a game being projected in ``season``.

    ``seasons`` is the season of each past game, oldest first. The newest game has age 0, the one
    before it 1, and so on: a half-life counts the subject's own games. Each offseason between a game
    and the one being projected adds ``offseason_games``, because a player changes more over a summer
    than over a month of the season. A season he missed whole adds its offseason too.

    Raises FeatureError if the games aren't oldest first, or one is of a later season than ``season``.
    """
    if any(later < earlier for earlier, later in pairwise(seasons)):
        raise FeatureError("The games handed to games_ago aren't oldest first.")
    if seasons and seasons[-1] > season:
        raise FeatureError(
            f"A game of {seasons[-1]} was handed to games_ago for a game of {season}. A feature reads only "
            "games before the one it is for."
        )
    count = len(seasons)
    return [(count - 1 - place) + offseason_games * (season - played) for place, played in enumerate(seasons)]


def recency_weights(ages: Sequence[float], half_life: float | None) -> list[float]:
    """A weight for each game from its age: 1 at age 0, and half as much each ``half_life`` after.

    With no half-life every game counts in full.
    """
    if half_life is None:
        return [1.0] * len(ages)
    if half_life <= 0:
        raise FeatureError(f"A half-life of {half_life:g} games isn't one. It is more than 0, or left out.")
    if any(age < 0 for age in ages):
        raise FeatureError("A game has an age below 0. A feature reads only games before the one it is for.")
    return [0.5 ** (age / half_life) for age in ages]


def tally(
    successes: Sequence[float], opportunities: Sequence[float], weights: Sequence[float] | None = None
) -> Tally:
    """Add up what happened in each game, under the games' weights.

    For a rate of counts, such as made threes per attempt, ``successes`` and ``opportunities`` are
    each game's counts. For the mean of a quantity, such as minutes a game, ``successes`` is the
    quantity and ``opportunities`` is 1 for each game. For a rate over time, such as points a minute,
    ``opportunities`` is the minutes.
    """
    if weights is None:
        weights = [1.0] * len(successes)
    if not len(successes) == len(opportunities) == len(weights):
        raise FeatureError(
            f"tally was handed {len(successes)} successes, {len(opportunities)} opportunities and "
            f"{len(weights)} weights. It takes one of each for each game."
        )
    if any(count < 0 for count in opportunities) or any(weight < 0 for weight in weights):
        raise FeatureError("tally was handed an opportunity count or a weight below 0.")
    return Tally(
        math.fsum(weight * made for weight, made in zip(weights, successes, strict=True)),
        math.fsum(weight * count for weight, count in zip(weights, opportunities, strict=True)),
        math.fsum(weight * weight * count for weight, count in zip(weights, opportunities, strict=True)),
    )


def shrink(counted: Tally, prior: float | None, k: float) -> Estimate | None:
    """Pull a tally's rate toward a prior: (successes + k x prior) / (opportunities + k).

    ``k`` is the number of opportunities at which the estimate is half the subject's own rate and half
    the prior. The prior counts as k opportunities in the sample too, so with nothing counted the
    estimate is the prior, with a sample of k.

    With no prior, which a caller has when a layer before had nothing to give, the tally's own rate is
    given as it is. Returns None when there is neither a prior nor an opportunity: the feature gives a
    missing value then, and never zero.
    """
    if k < 0:
        raise FeatureError(f"A k of {k:g} isn't one. It is 0 or more.")
    if prior is None or k == 0:
        own = counted.rate
        return None if own is None else Estimate(own, counted.sample)
    weight = counted.opportunities + k
    return Estimate((counted.successes + k * prior) / weight, weight**2 / (counted.squares + k))


def layered(prior: float | None, layers: Sequence[tuple[Tally, float]]) -> Estimate | None:
    """Shrink through layers: each layer's estimate is the prior of the next.

    ``prior`` is the first layer's, such as the league rate for the player's role. ``layers`` are the
    tallies after it with the k each is shrunk by, oldest first: the previous seasons, then this one.
    A feature that adjusts a layer before it is used, as for age, calls ``shrink`` layer by layer.

    Returns None when no layer has an opportunity and there is no prior.
    """
    if not layers:
        raise FeatureError("layered was handed no layer to shrink.")
    estimate: Estimate | None = None
    for counted, k in layers:
        # A layer with nothing to add, and no k to count the prior by, leaves the estimate as it was.
        estimate = shrink(counted, prior, k) or estimate
        prior = estimate.rate if estimate is not None else None
    return estimate


def spread(values: Sequence[float], weights: Sequence[float] | None = None) -> float | None:
    """How far a quantity varies from game to game around its weighted mean: the weighted standard
    deviation, corrected for the mean being worked out from the same games.

    Returns None where it can't be told: fewer than two games with any weight, or fewer than two
    games' worth of weight.
    """
    if weights is None:
        weights = [1.0] * len(values)
    if len(values) != len(weights):
        raise FeatureError(f"spread was handed {len(values)} values and {len(weights)} weights.")
    # One game has no spread. The weight left below would come to none for it, but rounding can
    # leave a little, and with it a spread of nothing or next to nothing.
    if sum(weight > 0 for weight in weights) < 2:
        return None
    total = math.fsum(weights)
    squares = math.fsum(weight * weight for weight in weights)
    # The weight left once the mean has used up one game's worth.
    free = total - squares / total if total > 0 else 0.0
    if free <= 0:
        return None
    mean = math.fsum(weight * value for weight, value in zip(weights, values, strict=True)) / total
    apart = math.fsum(weight * (value - mean) ** 2 for weight, value in zip(weights, values, strict=True))
    return math.sqrt(apart / free)


def is_garbage_time(
    start_seconds: float,
    margin: float,
    *,
    margin_at_least: float = GARBAGE_TIME_MARGIN,
    seconds_left_under: float = GARBAGE_TIME_SECONDS_LEFT,
) -> bool:
    """Whether a possession is garbage time: a large margin late in the game.

    ``start_seconds`` is when it starts, in seconds of game time from the tip, and ``margin`` either
    team's lead then, as ``core.possessions`` has them. The starting rule is a margin of 20 or more
    with under 8 minutes of regulation left. Skill rates leave such possessions out, because
    rotations and effort change. The rotation model keeps them.
    """
    return start_seconds > REGULATION_SECONDS - seconds_left_under and abs(margin) >= margin_at_least
