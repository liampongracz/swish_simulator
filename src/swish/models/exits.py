"""Early exits (B14) in the rotation: the chance each minute on the floor that a player leaves the
game for good, through injury, ejection or his coach's call, before it is decided.

The design is in the Minutes and rotation tab, under "Part 5: game events". What was chosen is in
docs/decisions/2026-12-13-fatigue-and-early-exits.md.

``exit_rate`` reads the league's rate once for a context, in exits for each second on the floor.
The simulator draws for each player of each simulated game, before the tip, how long he may be on
the floor before he leaves: an exponential draw at that rate, so most draws are longer than any
night.
"""

from swish.features import Context

__all__ = ["exit_rate"]

SECONDS_A_MINUTE = 60


def exit_rate(context: Context) -> float:
    """The league's chance each second on the floor that a player leaves the game for good. 0 where
    the context has none, as one built for stage 1 or before the league has a minute counted."""
    per_minute = context.number("B14", "per_minute")
    return 0.0 if per_minute is None or per_minute <= 0 else per_minute / SECONDS_A_MINUTE
