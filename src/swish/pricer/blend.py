"""The blend of model and market in log odds, and the fits that give its weight.

The design is in the Pricer tab, under "Comparing model and market", and the Backtest and scoring
tab, under "Scoring against the market". What was chosen is in docs/decisions/2026-12-16-the-pricer.md.

``blend`` is ``logit(blend) = w * logit(model) + (1 - w) * logit(market)``. It is stored beside the
model's chance and never replaces it. The flag reads it: a bet is flagged on the blend at the line
of the best price (``blend_at``), since the closing line value test of 2026-12-20 found the model's
own chance too sure of itself and the blend not
(docs/decisions/2026-12-20-closing-line-value.md).

- ``fit_weight`` finds the ``w`` between 0 and 1 that gives the results the highest likelihood:
  the weight the pricer's settings take.
- ``weight_test`` is the market weight test: the results fitted on the market's log odds and the
  model's together, with no intercept. A model weight clearly above zero says the model knows
  something the market doesn't. The fit is pulled lightly toward a market the model adds nothing to
  (``RIDGE``), and each Newton step is halved until it improves the fit, so a small sample, or a
  resample whose results the log odds split perfectly, gives finite weights.

Both take each line's chance given no push and whether the side won, pushes left out.
"""

import math
from collections.abc import Sequence

import numpy as np

__all__ = ["EDGE", "RIDGE", "blend", "blend_at", "fit_weight", "log_loss", "logit", "weight_test"]

# A chance is held this far from 0 and 1 before its log odds or its log loss are taken, here and in
# the backtest's gate (``swish.backtest.gate``).
EDGE = 1e-4
# The market weight test's pull toward a market the model adds nothing to, weights of 1 on the
# market and 0 on the model: a penalty of half this times the squared distance from them. Against a
# season of lines it is nothing; it keeps the weights finite where the results are split perfectly.
RIDGE = 1.0
# Log odds are held within this before they are turned back into a chance.
_MOST_ODDS = 500.0


def logit(chance: np.ndarray | float) -> np.ndarray:
    held = np.clip(np.asarray(chance, dtype=float), EDGE, 1 - EDGE)
    found: np.ndarray = np.log(held / (1 - held))
    return found


def _sigmoid(odds: np.ndarray) -> np.ndarray:
    found: np.ndarray = 1 / (1 + np.exp(-np.clip(odds, -_MOST_ODDS, _MOST_ODDS)))
    return found


def blend(model: float, market: float, weight: float) -> float:
    """The model's and the market's chances blended in log odds, ``weight`` on the model."""
    odds = weight * logit(model) + (1 - weight) * logit(market)
    return float(_sigmoid(np.asarray(odds)))


def blend_at(model_there: float, model: float, market: float, weight: float) -> float:
    """The blend at another line than the market's: of the model's chance there, and the market's
    moved there by the model's own difference between the two lines, as the pricer moves it for
    its off-market mark. ``model`` and ``market`` are the two chances at the market's line."""
    return blend(model_there, market + (model_there - model), weight)


def log_loss(chances: Sequence[float] | np.ndarray, won: Sequence[bool] | np.ndarray) -> float:
    """The average penalty for the chance given to what happened."""
    held = np.clip(np.asarray(chances, dtype=float), EDGE, 1 - EDGE)
    happened = np.asarray(won, dtype=bool)
    return float(-np.mean(np.where(happened, np.log(held), np.log(1 - held))))


def fit_weight(
    model: Sequence[float] | np.ndarray,
    market: Sequence[float] | np.ndarray,
    won: Sequence[bool] | np.ndarray,
) -> float:
    """The weight on the model, from 0 to 1, whose blend has the lowest log loss on these lines.

    The log loss of the blend is convex in the weight, so a golden-section search finds it."""
    mine, theirs = logit(np.asarray(model)), logit(np.asarray(market))
    happened = np.asarray(won, dtype=bool)

    def loss(weight: float) -> float:
        return log_loss(_sigmoid(weight * mine + (1 - weight) * theirs), happened)

    low, high = 0.0, 1.0
    ratio = (math.sqrt(5) - 1) / 2
    left, right = high - ratio * (high - low), low + ratio * (high - low)
    at_left, at_right = loss(left), loss(right)
    for _ in range(60):
        if at_left <= at_right:
            high, right, at_right = right, left, at_left
            left = high - ratio * (high - low)
            at_left = loss(left)
        else:
            low, left, at_left = left, right, at_right
            right = low + ratio * (high - low)
            at_right = loss(right)
    best = (low + high) / 2
    ends = {0.0: loss(0.0), 1.0: loss(1.0), best: loss(best)}
    return min(ends, key=lambda weight: (ends[weight], weight))


def weight_test(
    model: Sequence[float] | np.ndarray,
    market: Sequence[float] | np.ndarray,
    won: Sequence[bool] | np.ndarray,
) -> tuple[float, float]:
    """The market's weight and the model's: the coefficients of a logistic regression of the results
    on the two log odds, with no intercept, pulled toward 1 and 0 by ``RIDGE``, by Newton's method
    with each step halved until it improves the fit. A model that adds nothing has a model weight
    near 0 and a market weight near 1."""
    columns = np.column_stack([logit(np.asarray(market)), logit(np.asarray(model))])
    happened = np.asarray(won, dtype=float)
    start = np.array([1.0, 0.0])

    def fit(weights: np.ndarray) -> float:
        odds = columns @ weights
        likelihood = math.fsum(happened * odds - np.logaddexp(0.0, odds))
        return likelihood - RIDGE / 2 * float(np.sum((weights - start) ** 2))

    weights, now = start, fit(start)
    for _ in range(100):
        chance = _sigmoid(columns @ weights)
        gradient = columns.T @ (happened - chance) - RIDGE * (weights - start)
        curvature = (columns * (chance * (1 - chance))[:, None]).T @ columns + RIDGE * np.eye(2)
        step = np.linalg.solve(curvature, gradient)
        size, gain = 1.0, float(gradient @ step)
        tried, then = weights + step, fit(weights + step)
        while then < now + 1e-4 * size * gain and size > 1e-10:
            size /= 2
            tried, then = weights + size * step, fit(weights + size * step)
        if then < now:
            break
        moved = float(np.max(np.abs(tried - weights)))
        weights, now = tried, then
        if moved < 1e-10:
            break
    return float(weights[0]), float(weights[1])
