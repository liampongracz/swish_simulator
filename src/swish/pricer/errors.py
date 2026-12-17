"""The pricer's error."""

from swish.common import SwishError


class PricerError(SwishError):
    """The pricer can't do what was asked, and says why."""
