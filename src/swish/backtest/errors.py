"""What the backtest raises."""

from swish.common import SwishError


class BacktestError(SwishError):
    """The harness or a score was asked for something it can't do."""
