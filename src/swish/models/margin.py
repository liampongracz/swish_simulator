"""The margin's part in the minutes: how likely tonight's game is to end close, or far apart.

The design is in the Models tab, under "Part 3: how long", at "Deep bench" and "Blowouts". What was
chosen here is in docs/decisions/2026-12-08-the-margin-and-the-minutes.md.

A starter sits the end of a blowout and the last men on the bench play it. How far apart a game ends
isn't known before it, but its chance is: a game between a strong team and a weak one ends 20 apart
far more often than one between equals.

**How the chance of each band of margin is made:**

1. The game's expected margin is the baseline's, from the team anchors and the roster adjustment,
   with the minutes as they are before any of this.
2. The margin is taken to fall around it like a bell curve, as wide as the league's games have
   fallen from their ratings (I1's ``margin_spread``).
3. The chance of a band is the curve's share between its edges, on either side of zero: a game the
   home team loses by 25 empties the benches as one it wins by 25 does. A final margin is a whole
   number of points, so a band's edges are half a point outside it.

The feature builder gives what each band has meant: the share of his minutes a player of each role
and level has played in the games that ended in it (B10), and how much likelier a player deep on the
bench has been to enter one (B1). The baseline weighs each by these chances.
"""

import math
from itertools import pairwise

from swish.features.minutes import MARGIN_BANDS


def _below(points: float, expected: float, spread: float) -> float:
    """The chance that the margin is below ``points``."""
    return 0.5 * (1.0 + math.erf((points - expected) / (spread * math.sqrt(2.0))))


def margin_chances(expected: float, spread: float) -> tuple[float, ...]:
    """The chance that a game expected to end ``expected`` apart ends in each band of margin, either
    way: the close games first, then each of ``MARGIN_BANDS``. They sum to 1."""
    if spread <= 0:
        raise ValueError(f"A margin's spread must be above zero, and {spread} was given.")
    within = [
        _below(start - 0.5, expected, spread) - _below(0.5 - start, expected, spread)
        for start, _ in MARGIN_BANDS
    ]
    edges = [0.0, *within, 1.0]
    return tuple(high - low for low, high in pairwise(edges))
