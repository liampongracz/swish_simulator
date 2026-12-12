"""Fitted features: the ones that come from a regression and not from one subject's own counts.

A team's rating is worked out against the opponents it faced, so it can't be a tally of its own games.
It comes from a regression over every team's games at once. This module holds what those features
share. The design is in the Features tab, under "Opponent adjustment" and "Fitted features". The
choices it left open are in docs/decisions/2026-12-05-the-team-anchors.md.

**The pieces:**

1. A fit is as of a Monday, the reader's ``refit_day``. The design refits these features weekly, on
   all games before a Monday, and a backtest refits at the same weekly steps. A fit is worked out
   inside the build, from the reader's rows of before that Monday, so a live run and a backtest of
   the same game and cutoff get the same numbers without a saved fit to keep in step.
2. ``games_before`` reads the finished games a fit uses, one row a game, in a stated order.
3. ``weights_by_game`` gives each of those games a recency weight from the ages of its two teams.
4. ``fitted_once`` works a feature's fit out once for a reader, or once for a week where a walk's
   readers share a place to keep fits, since it is the same for every game read in that week.
5. ``ridge`` fits a penalized regression: each column's effect is pulled toward zero by its penalty,
   which counts as that many observations of weight 1 saying the effect is zero. It is the
   regression's form of the design's shrinkage, (successes + k x prior) / (opportunities + k).
6. ``logistic`` does the same for a chance: the log odds of a success are an offset plus the effects
   of a row's terms, each pulled toward zero. It is fitted on counts, a row for each group of trials
   alike in every term.
7. ``own_effects`` fits one effect for each owner of some rows, such as each player, on top of the
   rows' offsets.

Nothing here reads a clock or a file.
"""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from swish.features import queries
from swish.features.arithmetic import games_ago, recency_weights
from swish.features.define import Asked, tuning_of
from swish.features.errors import FeatureError
from swish.features.known import Known, refit_day

# A fitted number is kept to this many decimal places. The digits past them depend on the order a
# machine's arithmetic is done in, and a context's hash must not.
DECIMALS = 6
# The longest window any fit reads, in seasons: this one and the two before, for home court.
SEASONS_READ = 3
REGULATION_MINUTES = 48
OVERTIME_MINUTES = 5
# The season types whose games are played under playoff conditions.
PLAYOFF_TYPES = frozenset({"play_in", "playoffs"})

# A column of a regression: what kind of effect it is, and whose. ("offense", 1610612747) is one
# team's offense, ("team", 1610612747, 2025) one team in one season, and ("league",) an effect of no
# one team.
Column = tuple[str, *tuple[int, ...]]


def penalty_of(asked: Asked) -> float:
    """A fitted feature's k: the penalty its own effects are pulled toward zero by.

    Raises FeatureError if its entry in the registry has none.
    """
    if asked.settings.k is None:
        raise FeatureError(
            f"{asked.feature_id} is fitted, and its entry in the registry has no k. Give it one: the "
            "number of games, or of whatever it counts, that weigh as much as the prior."
        )
    return asked.settings.k


@dataclass(frozen=True)
class Played:
    """One finished game, as a fit reads it."""

    game_id: str
    season: int
    season_type: str
    game_date: date
    home_team_id: int
    away_team_id: int
    is_neutral_site: bool
    venue_id: int | None
    periods: int
    home_points: int
    home_possessions: int
    away_points: int
    away_possessions: int

    @property
    def possessions(self) -> float:
        """The game's possessions for one team: the average of the two teams' counts."""
        return (self.home_possessions + self.away_possessions) / 2

    @property
    def minutes(self) -> int:
        """The game's length: 48 minutes and 5 for each overtime."""
        return REGULATION_MINUTES + OVERTIME_MINUTES * (self.periods - 4)

    @property
    def is_playoff(self) -> bool:
        return self.season_type in PLAYOFF_TYPES


def games_before(known: Known, season: int, seasons: int) -> list[Played]:
    """The finished games a fit for a game of ``season`` uses, oldest first: those of that season and
    the ``seasons - 1`` before it, played before the refit day, with both teams' points and
    possessions counted. Preseason games are left out.

    The reader is asked once for the longest window any fit uses, and each fit takes its own seasons
    from that.
    """
    if not 1 <= seasons <= SEASONS_READ:
        raise FeatureError(f"A fit reads 1 to {SEASONS_READ} seasons of games, and was asked for {seasons}.")

    def read() -> list[Played]:
        first, before = season - SEASONS_READ + 1, refit_day(known.cutoff)
        return [Played(*row) for row in known.rows(queries.GAMES_TO_FIT, [first, season, before])]

    games = known.weekly(("the games a fit reads", season), read)
    return [played for played in games if played.season > season - seasons]


@dataclass(frozen=True)
class Fitted:
    """What one fit gives: each column's effect, for each team or arena with an effect of its own
    the weights of the games behind it, and the number of games it read."""

    effects: dict[Column, float]
    behind: dict[int, list[float]]
    games: int
    # The average length of those games in minutes, where the feature gives it.
    minutes: float | None = None
    # How far those games' margins fell from what the fit says of them, where the feature gives it.
    spread: float | None = None
    # How far their totals fell from it, where the feature gives it.
    total_spread: float | None = None

    def sample(self, subject: int, k: float) -> float:
        """The effective number of games behind one team's or arena's effect, the penalty's k among
        them."""
        return sample(self.behind.get(subject, []), k)


def fitted_once[Fit](asked: Asked, fit: Callable[[Asked], Fit]) -> Fit:
    """A feature's fit, worked out once for each reader, or once for each week where the readers
    share a place to keep fits. A fit is over the league's games of before a Monday, so it is the same
    for every game of one season read in that week."""
    key = ("fit", asked.feature_id, asked.game.season, tuning_of(asked.settings))
    return asked.known.weekly(key, lambda: fit(asked))


def weights_by_game(
    games: Sequence[Played], season: int, half_life: float | None, offseason_games: float
) -> list[float]:
    """A recency weight for each game, for a fit that projects a game of ``season``.

    A half-life counts a team's own games, and a game has two teams. Its age is the average of the
    two teams' ages, each counted back from that team's latest game, with every offseason since
    counted as ``offseason_games`` extra. The weight is then the same as the two teams' own weights
    multiplied together and the square root taken.
    """
    places: defaultdict[int, list[int]] = defaultdict(list)
    for place, game in enumerate(games):
        places[game.home_team_id].append(place)
        places[game.away_team_id].append(place)
    ages = [0.0] * len(games)
    for team_places in places.values():
        team_ages = games_ago([games[place].season for place in team_places], season, offseason_games)
        for place, age in zip(team_places, team_ages, strict=True):
            ages[place] += age / 2
    return recency_weights(ages, half_life)


def ridge(
    rows: Sequence[Mapping[Column, float]],
    outcomes: Sequence[float],
    weights: Sequence[float],
    penalties: Mapping[str, float],
) -> dict[Column, float]:
    """Fit outcome = the sum of each column's effect times the row's value in it, by weighted least
    squares, with each effect pulled toward zero by the penalty of its kind.

    ``rows`` holds, for each observation, its value in each column it has one in. ``penalties`` gives
    a penalty for a kind of column, and a kind without one isn't pulled at all. An effect the rows
    can't tell apart from another comes out as the smallest numbers that fit.

    Raises FeatureError if the three sequences differ in length or a weight or a penalty is below 0.
    """
    if not len(rows) == len(outcomes) == len(weights):
        raise FeatureError(
            f"ridge was handed {len(rows)} rows, {len(outcomes)} outcomes and {len(weights)} weights. "
            "It takes one of each for each observation."
        )
    if any(weight < 0 for weight in weights) or any(penalty < 0 for penalty in penalties.values()):
        raise FeatureError("ridge was handed a weight or a penalty below 0.")
    columns = sorted({column for row in rows for column in row})
    if not columns:
        return {}
    _, weighted, normal = _normal(rows, weights, penalties, columns)
    effects, *_ = np.linalg.lstsq(normal, weighted.T @ np.asarray(outcomes, dtype=float), rcond=None)
    # Minus zero prints differently from zero and means the same.
    return {
        column: round(float(effect), DECIMALS) + 0.0 for column, effect in zip(columns, effects, strict=True)
    }


def _normal(
    rows: Sequence[Mapping[Column, float]],
    weights: Sequence[float],
    penalties: Mapping[str, float],
    columns: Sequence[Column],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The rows as a matrix with a column for each of ``columns``, the same with each row multiplied
    by its weight, and the matrix ``ridge`` solves: the second times the first, plus the penalties."""
    place = {column: index for index, column in enumerate(columns)}
    design = np.zeros((len(rows), len(columns)))
    for index, row in enumerate(rows):
        for column, value in row.items():
            design[index, place[column]] = value
    weighted = design * np.asarray(weights, dtype=float)[:, None]
    normal = weighted.T @ design + np.diag([penalties.get(column[0], 0.0) for column in columns])
    return design, weighted, normal


# A set of observations the fit gives back whole, whatever they say, has no miss with them left
# out: nothing else speaks for it. Its misses are left as the fit with them in has them.
_ALL_ITS_OWN = 1e-9


def left_out(
    rows: Sequence[Mapping[Column, float]],
    outcomes: Sequence[float],
    weights: Sequence[float],
    penalties: Mapping[str, float],
    together: int = 1,
) -> list[float]:
    """How far each outcome falls from what ``ridge`` says of it when fitted without it: the
    outcome less the fitted value, one for each observation.

    The observations are left out ``together`` at a time, in the order given: with 2, the first two
    are left out of the fit that speaks for either, then the next two. A game's two teams are left
    out together that way.

    A fit's misses on the observations it was fitted to are smaller than its misses on a new one,
    since it has bent toward each of them. These are its misses on a new one. Nothing is fitted
    again: for least squares with fixed penalties, the misses with a set left out follow exactly
    from the misses with it in and from how far the fit bends toward that set.

    Raises FeatureError if the three sequences differ in length or aren't a whole number of sets
    of one or more.
    """
    if not len(rows) == len(outcomes) == len(weights) or together < 1 or len(rows) % together:
        raise FeatureError(
            f"left_out was handed {len(rows)} rows, {len(outcomes)} outcomes and {len(weights)} weights, "
            f"to leave out {together} at a time. It takes one of each for each observation, and a whole "
            "number of sets."
        )
    columns = sorted({column for row in rows for column in row})
    if not columns:
        return [float(outcome) for outcome in outcomes]
    design, weighted, normal = _normal(rows, weights, penalties, columns)
    given = np.asarray(outcomes, dtype=float)
    inverse = np.linalg.pinv(normal)
    missed = (given - design @ (inverse @ (weighted.T @ given))).reshape(-1, together)
    # How far the fitted value of each observation of a set moves with the outcome of each: the
    # set's rows, times the inverse, times the set's weighted rows.
    sets = (design @ inverse).reshape(-1, together, len(columns))
    bends = np.einsum("sap,sbp->sab", sets, weighted.reshape(-1, together, len(columns)))
    left = np.eye(together) - bends
    found = missed.copy()
    told = np.abs(np.linalg.det(left)) > _ALL_ITS_OWN
    if told.any():
        found[told] = np.linalg.solve(left[told], missed[told][:, :, None])[:, :, 0]
    return [float(one) for one in found.reshape(-1)]


Term = tuple[str, ...]
# The log odds are held this far from certainty, so a rate of 0 or 1 still has log odds.
_ODDS_FLOOR = 1e-6
_NEWTON_STEPS = 100
_MOST_ODDS = 30.0
_MOST_STEP = 2.0


def held(chance: float) -> float:
    """A probability held a millionth away from 0 and from 1, so it has log odds and some spread."""
    return min(max(chance, _ODDS_FLOOR), 1.0 - _ODDS_FLOOR)


def log_odds(chance: float) -> float:
    """The log odds of a probability, which is held a millionth away from 0 and from 1."""
    return float(np.log(held(chance) / (1.0 - held(chance))))


def chance_of(odds: float) -> float:
    """The probability that has these log odds."""
    return float(np.exp(-np.logaddexp(0.0, -odds)))


def logistic(
    rows: Sequence[Sequence[Term]],
    successes: Sequence[float],
    trials: Sequence[float],
    offsets: Sequence[float],
    penalties: Mapping[Term, float],
) -> dict[Term, float]:
    """Fit a chance to counted rows: the log odds of a success in a row are the row's offset plus the
    effects of the terms the row has, and each effect is pulled toward zero by its term's penalty.

    A row is a group of ``trials`` alike in every term, of which ``successes`` succeeded, so a
    million players count as a few hundred rows. A term's penalty is the weight of evidence saying
    its effect is zero: a penalty of k x p x (1 - p) pulls about as hard as k trials at the chance p.
    Every term has one, which is what makes a term that never or always succeeded come out finite.

    Raises FeatureError if the sequences differ in length, a row has more successes than trials or
    fewer than none, or a term's penalty is missing or not above 0.
    """
    if not len(rows) == len(successes) == len(trials) == len(offsets):
        raise FeatureError(
            f"logistic was handed {len(rows)} rows, {len(successes)} successes, {len(trials)} trials and "
            f"{len(offsets)} offsets. It takes one of each for each row."
        )
    if any(not 0 <= won <= tried for won, tried in zip(successes, trials, strict=True)):
        raise FeatureError("logistic was handed a row with more successes than trials, or fewer than none.")
    terms = sorted({term for row in rows for term in row})
    if not terms:
        return {}
    unpulled = [term for term in terms if not penalties.get(term, 0.0) > 0]
    if unpulled:
        named = ", ".join("/".join(term) for term in unpulled[:3])
        raise FeatureError(f"logistic was handed no penalty above 0 for {named}. Every term has one.")
    place = {term: index for index, term in enumerate(terms)}
    design = np.zeros((len(rows), len(terms)))
    for index, row in enumerate(rows):
        for term in row:
            design[index, place[term]] = 1.0
    won, tried = np.asarray(successes, dtype=float), np.asarray(trials, dtype=float)
    offset, pull = np.asarray(offsets, dtype=float), np.array([penalties[term] for term in terms])

    def likelihood(effects: np.ndarray) -> float:
        odds = offset + design @ effects
        return float(np.sum(won * odds - tried * np.logaddexp(0.0, odds)) - 0.5 * np.sum(pull * effects**2))

    effects = np.zeros(len(terms))
    for _ in range(_NEWTON_STEPS):
        chance = np.exp(-np.logaddexp(0.0, -(offset + design @ effects)))
        slope = design.T @ (won - tried * chance) - pull * effects
        curve = (design * (tried * chance * (1.0 - chance))[:, None]).T @ design + np.diag(pull)
        step, *_ = np.linalg.lstsq(curve, slope, rcond=None)
        # A full step can overshoot where a term never succeeded, so it is halved until it gains.
        size, here = 1.0, likelihood(effects)
        while likelihood(effects + size * step) < here and size > 1e-6:
            size /= 2
        # Past these log odds a chance is nothing or certain to more places than are kept.
        moved = np.clip(effects + size * step, -_MOST_ODDS, _MOST_ODDS)
        change, effects = float(np.max(np.abs(moved - effects))), moved
        if change < 1e-10:
            break
    return {term: round(float(effect), DECIMALS) + 0.0 for term, effect in zip(terms, effects, strict=True)}


# How many rows of a wide fit are added to its curvature at a time. It bounds the memory used.
_WIDE_CHUNK = 50_000


def logistic_wide(
    places: np.ndarray, successes: np.ndarray, trials: np.ndarray, pull: np.ndarray
) -> np.ndarray:
    """Fit a chance to counted rows, as ``logistic`` does, where the rows are many and each has
    only a few of the terms: the log odds of a success in a row are the sum of the effects of the
    terms it has, each pulled toward zero by its penalty.

    ``places`` has a row for each observation and, across it, the places of the terms the row has
    among ``pull``, the penalty of each term. A place below 0 is no term. A row has no term twice.
    The rows are never laid out as a matrix of every term, so two seasons of shots, each with a
    shooter and five defenders among a thousand players, fit in memory. The effects come back in
    the order of ``pull``, kept to ``DECIMALS`` places.

    Raises FeatureError if the rows differ in number, a row has more successes than trials or
    fewer than none, a place is past the terms, or a penalty is not above 0.
    """
    won, tried = np.asarray(successes, dtype=float), np.asarray(trials, dtype=float)
    pull = np.asarray(pull, dtype=float)
    if places.ndim != 2 or not len(places) == len(won) == len(tried):
        raise FeatureError(
            f"logistic_wide was handed {len(places)} rows of places, {len(won)} successes and "
            f"{len(tried)} trials. It takes one of each for each row."
        )
    if np.any(won < 0) or np.any(won > tried):
        raise FeatureError(
            "logistic_wide was handed a row with more successes than trials, or fewer than none."
        )
    terms = len(pull)
    if np.any(pull <= 0) or (places.size and int(places.max()) >= terms):
        raise FeatureError(
            "logistic_wide was handed a penalty that is not above 0, or a place past its terms. Every "
            "term has a penalty."
        )
    if not terms:
        return np.zeros(0)
    has = places >= 0
    at = np.where(has, places, 0)

    def odds_at(effects: np.ndarray) -> np.ndarray:
        summed: np.ndarray = np.where(has, effects[at], 0.0).sum(axis=1)
        return summed

    def likelihood(effects: np.ndarray) -> float:
        odds = odds_at(effects)
        return float(np.sum(won * odds - tried * np.logaddexp(0.0, odds)) - 0.5 * np.sum(pull * effects**2))

    effects = np.zeros(terms)
    for _ in range(_NEWTON_STEPS):
        chance = np.exp(-np.logaddexp(0.0, -odds_at(effects)))
        missed = (won - tried * chance)[:, None] * has
        slope = np.bincount(at.ravel(), weights=missed.ravel(), minlength=terms) - pull * effects
        weight = tried * chance * (1.0 - chance)
        curve = np.zeros(terms * terms)
        for start in range(0, len(at), _WIDE_CHUNK):
            some, there = at[start : start + _WIDE_CHUNK], has[start : start + _WIDE_CHUNK]
            pairs = some[:, :, None] * terms + some[:, None, :]
            both = (there[:, :, None] & there[:, None, :]) * weight[start : start + _WIDE_CHUNK, None, None]
            curve += np.bincount(pairs.ravel(), weights=both.ravel(), minlength=terms * terms)
        # Every term is pulled, so the curvature can be solved outright, which is far quicker for
        # a thousand players than the smallest numbers that fit.
        curved = curve.reshape(terms, terms) + np.diag(pull)
        try:
            step = np.linalg.solve(curved, slope)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(curved, slope, rcond=None)[0]
        # A full step can overshoot where a term never succeeded, so it is halved until it gains.
        size, here = 1.0, likelihood(effects)
        while likelihood(effects + size * step) < here and size > 1e-6:
            size /= 2
        moved = np.clip(effects + size * step, -_MOST_ODDS, _MOST_ODDS)
        change, effects = float(np.max(np.abs(moved - effects))), moved
        if change < 1e-10:
            break
    rounded: np.ndarray = np.round(effects, DECIMALS) + 0.0
    return rounded


def linear_wide(places: np.ndarray, values: np.ndarray, weights: np.ndarray, pull: np.ndarray) -> np.ndarray:
    """Fit a number to weighted rows where the rows are many and each has only a few of the terms,
    as ``logistic_wide`` fits a chance: a row's number is the sum of the effects of the terms it
    has, each pulled toward zero by its penalty, and the squared misses are weighed by the rows'
    weights.

    ``places`` has a row for each observation and, across it, the places of the terms the row has
    among ``pull``, the penalty of each term. A place below 0 is no term. A row has no term twice.
    A term's penalty is in the weight's own unit: an effect read from rows of weight n, with
    nothing else to explain them, keeps n over n + its penalty of itself. The effects come back in
    the order of ``pull``, kept to ``DECIMALS`` places.

    Raises FeatureError if the rows differ in number, a weight is below 0, a place is past the
    terms, or a penalty is not above 0.
    """
    y, weight = np.asarray(values, dtype=float), np.asarray(weights, dtype=float)
    pull = np.asarray(pull, dtype=float)
    if places.ndim != 2 or not len(places) == len(y) == len(weight):
        raise FeatureError(
            f"linear_wide was handed {len(places)} rows of places, {len(y)} values and {len(weight)} "
            "weights. It takes one of each for each row."
        )
    if np.any(weight < 0):
        raise FeatureError("linear_wide was handed a row with a weight below 0.")
    terms = len(pull)
    if np.any(pull <= 0) or (places.size and int(places.max()) >= terms):
        raise FeatureError(
            "linear_wide was handed a penalty that is not above 0, or a place past its terms. Every "
            "term has a penalty."
        )
    if not terms:
        return np.zeros(0)
    has = places >= 0
    at = np.where(has, places, 0)
    # The normal equations, added up a pair of a row's terms at a time.
    crossed, summed = np.zeros(terms * terms), np.zeros(terms)
    for one in range(places.shape[1]):
        mine = np.where(has[:, one], weight, 0.0)
        summed += np.bincount(at[:, one], weights=mine * y, minlength=terms)
        for other in range(places.shape[1]):
            both = np.where(has[:, other], mine, 0.0)
            crossed += np.bincount(at[:, one] * terms + at[:, other], weights=both, minlength=terms * terms)
    square = crossed.reshape(terms, terms)
    square[np.diag_indices(terms)] += pull
    effects: np.ndarray = np.round(np.linalg.solve(square, summed), DECIMALS)
    return effects


def own_effects(
    owners: Sequence[int],
    successes: Sequence[float],
    trials: Sequence[float],
    offsets: Sequence[float],
    k: float,
) -> dict[int, float]:
    """Fit an effect of its own for each owner of some counted rows, such as a player: the log odds of
    a success in a row are the row's offset plus its owner's effect, and each effect is pulled toward
    zero about as hard as ``k`` more of that owner's trials saying it is zero.

    It is ``logistic`` with one term a row, where no two owners share a row, so each owner's effect is
    found on its own, and thousands of owners cost little more than a few. An owner's penalty is k
    times the mean of p x (1 - p) over its trials at their offsets.

    Raises FeatureError if the sequences differ in length, a row has more successes than trials or
    fewer than none, or k isn't above 0.
    """
    if not len(owners) == len(successes) == len(trials) == len(offsets):
        raise FeatureError(
            f"own_effects was handed {len(owners)} owners, {len(successes)} successes, {len(trials)} trials "
            f"and {len(offsets)} offsets. It takes one of each for each row."
        )
    if any(not 0 <= won <= tried for won, tried in zip(successes, trials, strict=True)):
        raise FeatureError(
            "own_effects was handed a row with more successes than trials, or fewer than none."
        )
    if not k > 0:
        raise FeatureError(f"own_effects was handed a k of {k:g}. It is above 0.")
    names = sorted(set(owners))
    if not names:
        return {}
    place = {name: index for index, name in enumerate(names)}
    of = np.array([place[owner] for owner in owners])
    won, tried = np.asarray(successes, dtype=float), np.asarray(trials, dtype=float)
    offset, count = np.asarray(offsets, dtype=float), len(names)

    def spread_at(effects: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        chance = np.exp(-np.logaddexp(0.0, -(offset + effects[of])))
        return chance, np.bincount(of, tried * chance * (1.0 - chance), count)

    _, spread = spread_at(np.zeros(count))
    each = np.maximum(spread / np.maximum(np.bincount(of, tried, count), 1.0), _ODDS_FLOOR)
    pull = k * each
    effects = np.zeros(count)
    for _ in range(_NEWTON_STEPS):
        chance, spread = spread_at(effects)
        slope = np.bincount(of, won - tried * chance, count) - pull * effects
        # One owner's likelihood bends one way only, so a step held to a fixed size can't run away.
        step = np.clip(slope / (spread + pull), -_MOST_STEP, _MOST_STEP)
        effects = np.clip(effects + step, -_MOST_ODDS, _MOST_ODDS)
        if float(np.max(np.abs(step))) < 1e-10:
            break
    return {name: round(float(effect), DECIMALS) + 0.0 for name, effect in zip(names, effects, strict=True)}


def slope(
    along: np.ndarray, successes: np.ndarray, trials: np.ndarray, offsets: np.ndarray, k: float
) -> float:
    """Fit how the log odds of a success move with one number: the log odds in a row are the row's
    offset plus a slope times the row's number of ``along``, and the slope is pulled toward zero
    about as hard as ``k`` more trials saying it is zero.

    A row is a group of ``trials`` alike in the offset and the number, of which ``successes``
    succeeded. The penalty is k times the mean of p x (1 - p) x the number squared over the trials
    at their offsets, so a slope read from n trials keeps about n over n + k of itself. The slope
    comes back kept to ``DECIMALS`` places, and is 0 where the number doesn't vary.

    Raises FeatureError if the arrays differ in length, a row has more successes than trials or
    fewer than none, or k isn't above 0.
    """
    x, won, tried = (np.asarray(rows, dtype=float) for rows in (along, successes, trials))
    offset = np.asarray(offsets, dtype=float)
    if not len(x) == len(won) == len(tried) == len(offset):
        raise FeatureError(
            f"slope was handed {len(x)} numbers, {len(won)} successes, {len(tried)} trials and "
            f"{len(offset)} offsets. It takes one of each for each row."
        )
    if np.any(won < 0) or np.any(won > tried):
        raise FeatureError("slope was handed a row with more successes than trials, or fewer than none.")
    if not k > 0:
        raise FeatureError(f"slope was handed a k of {k:g}. It is above 0.")
    total = float(tried.sum())
    if total <= 0:
        return 0.0

    def bend_at(fitted: float) -> tuple[np.ndarray, float]:
        chance = np.exp(-np.logaddexp(0.0, -(offset + fitted * x)))
        return chance, float(np.sum(tried * chance * (1.0 - chance) * x * x))

    _, flat = bend_at(0.0)
    if flat <= 0:
        return 0.0
    pull = k * flat / total
    fitted = 0.0
    for _ in range(_NEWTON_STEPS):
        chance, bend = bend_at(fitted)
        step = (float(np.sum((won - tried * chance) * x)) - pull * fitted) / (bend + pull)
        # The likelihood bends one way only, so a step held to a fixed size can't run away.
        step = min(max(step, -_MOST_STEP), _MOST_STEP)
        fitted += step
        if abs(step) < 1e-10:
            break
    return round(fitted, DECIMALS) + 0.0


def tilt(shares: np.ndarray, along: np.ndarray, counts: np.ndarray, k: float) -> float:
    """Fit how a choice among a few leans with one number: in each row one of several is chosen,
    each with a share to start from, and the chance of each is its share times e to the power of
    a slope times its own number of ``along``, over the sum of that across the row. The slope is
    pulled toward zero about as hard as ``k`` more choices saying it is zero.

    ``shares``, ``along`` and ``counts`` each have a row for each group of choices alike and a
    column for each thing that can be chosen: its share, its number, and how many times it was.
    A row's shares needn't add to 1. The penalty is k times the mean, over the choices, of how far
    the numbers in a row are spread under its shares, so a slope read from n choices keeps about n
    over n + k of itself. The slope comes back kept to ``DECIMALS`` places, and is 0 where the
    numbers don't vary within any row.

    Raises FeatureError if the arrays differ in shape, a share isn't above 0, a count is below 0,
    or k isn't above 0.
    """
    start, x, chosen = (np.asarray(rows, dtype=float) for rows in (shares, along, counts))
    if not start.shape == x.shape == chosen.shape or start.ndim != 2:
        raise FeatureError(
            f"tilt was handed shares of shape {start.shape}, numbers of shape {x.shape} and counts of "
            f"shape {chosen.shape}. It takes a row for each group and a column for each choice in all "
            "three."
        )
    if np.any(start <= 0) or np.any(chosen < 0):
        raise FeatureError("tilt was handed a share that isn't above 0, or a count below 0.")
    if not k > 0:
        raise FeatureError(f"tilt was handed a k of {k:g}. It is above 0.")
    each = chosen.sum(axis=1)
    total = float(each.sum())
    if total <= 0:
        return 0.0
    logged = np.log(start)
    happened = float((chosen * x).sum())

    def lean_at(fitted: float) -> tuple[float, float]:
        scores = logged + fitted * x
        chance = np.exp(scores - scores.max(axis=1, keepdims=True))
        chance /= chance.sum(axis=1, keepdims=True)
        mean = (chance * x).sum(axis=1)
        spread = (chance * x * x).sum(axis=1) - mean * mean
        return float((each * mean).sum()), float((each * spread).sum())

    _, flat = lean_at(0.0)
    if flat <= 0:
        return 0.0
    pull = k * flat / total
    fitted = 0.0
    for _ in range(_NEWTON_STEPS):
        expected, bend = lean_at(fitted)
        step = (happened - expected - pull * fitted) / (bend + pull)
        # The likelihood bends one way only, so a step held to a fixed size can't run away.
        step = min(max(step, -_MOST_STEP), _MOST_STEP)
        fitted += step
        if abs(step) < 1e-10:
            break
    return round(fitted, DECIMALS) + 0.0


def sample(weights: Sequence[float], k: float) -> float:
    """The effective number of observations behind one column's effect: those of its own rows, by
    their weights, with the penalty counted as ``k`` more of weight 1. It is ``shrink``'s sample."""
    total = float(np.sum(np.asarray(weights, dtype=float))) + k
    squares = float(np.sum(np.square(np.asarray(weights, dtype=float)))) + k
    return round(total * total / squares, DECIMALS) if squares > 0 else 0.0
