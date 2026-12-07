"""The harness, scoring, reports and the residual audit.

So far a thin slice: ``walk`` projects a stretch of past dates one at a time, each from what was known
at the cutoff, the naive references are the first projectors, and ``compare_by_date`` says whether one
version beats another by more than the noise.
"""

from swish.backtest.errors import BacktestError
from swish.backtest.scoring import (
    Band,
    Compared,
    Counts,
    Scored,
    absolute_error,
    calibration,
    compare_by_date,
    counts_missing,
    log_loss,
    mean,
    signed_error,
    squared_error,
)
from swish.backtest.walk import Projection, Projector, Walked, cutoff_of, walk, walk_each

__all__ = [
    "BacktestError",
    "Band",
    "Compared",
    "Counts",
    "Projection",
    "Projector",
    "Scored",
    "Walked",
    "absolute_error",
    "calibration",
    "compare_by_date",
    "counts_missing",
    "cutoff_of",
    "log_loss",
    "mean",
    "signed_error",
    "squared_error",
    "walk",
    "walk_each",
]
