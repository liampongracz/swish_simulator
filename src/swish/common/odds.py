"""Prices as they are written. The pricer works in decimal odds, and people read American ones."""

import math


def american_of(decimal: float) -> int:
    """A decimal price in American odds, rounded to the whole number. Even money is +100.

    Raises ValueError for a price of 1 or less, or one that isn't a finite number, which has none."""
    if not math.isfinite(decimal) or decimal <= 1:
        raise ValueError(f"A decimal price of {decimal} has no American odds.")
    if decimal >= 2:
        return round((decimal - 1) * 100)
    return round(-100 / (decimal - 1))
