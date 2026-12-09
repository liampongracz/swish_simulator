"""The range of each statistic in a player's line: how far from its average it may fall.

The design is in the Simulator tab, in the table of the three stages: "For the range, each player's
line is drawn: minutes from the spread of past minutes misses, then each statistic as a count around
the rate times those minutes." What was chosen here is in
docs/decisions/2026-12-08-the-range-of-a-line.md.

Nothing is drawn at random here. The chance of every count is worked out, which gives the same
ranges on every run, and the simulator can draw from the same chances when it needs whole lines.

**How the chances of a player's count are made:**

1. His minutes if he plays are the baseline's (``player_minutes``).
2. How far minutes fall from what was expected is the league's (B1), for players expected to play
   about as many: the miss at every fifth percent of the games. Added to his minutes, and held
   between none and a whole game, they give the minutes he may play. ``DRAWS`` of them, each as
   likely as the next, stand in for the rest, moved together so that their mean is his minutes.
3. At each of those minutes the count expected is his rate (C12) times them.
4. Around a count expected to be m, the count falls with a squared miss of
   ``spread * m + growth * m**2`` on average, which are the league's two numbers for the statistic
   (C12). The chance of each whole count is the negative binomial's with that mean and spread, or
   the Poisson's where the spread is no wider than its own.
5. The chance of a count is its mean chance over the minutes of step 2.

A range is the middle of those chances: the 50 percent range leaves a quarter of them below it and a
quarter above. A count is a whole number, so its chance is spread evenly from half below it to half
above, and a range's ends fall between whole numbers.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from swish.features import Context
from swish.features.box_rates import STATS, growth_of, rate_of, spread_of
from swish.features.minutes import MISS_PERCENTS, miss_at, miss_band
from swish.models.baseline import REGULATION_MINUTES, player_minutes

# The minutes a player may play are stood in for by this many, each as likely as the next.
DRAWS = 20
# The ranges the baseline is held to: the middle half of what may happen, and the middle four fifths.
RANGES = (0.5, 0.8)
MINUTES = "minutes"
DECIMALS = 6
# The chances of the counts above this many spreads past the highest count expected are left out.
_SPREADS_KEPT = 8.0


def minutes_at(projected: float, misses: Sequence[float], shares: Sequence[float]) -> list[float]:
    """The minutes a player projected for ``projected`` plays at each share of his games, lowest
    first, given how far minutes fall from what was expected at each of ``MISS_PERCENTS``. Between
    two percents a miss is read off the line between them, and below the first and above the last
    off the line through the nearest two. No one plays less than none or more than a whole game."""
    known = [percent / 100 for percent in MISS_PERCENTS]
    low = misses[0] - (misses[1] - misses[0]) * known[0] / (known[1] - known[0])
    high = misses[-1] + (misses[-1] - misses[-2]) * (1 - known[-1]) / (known[-1] - known[-2])
    missed = np.interp(shares, [0.0, *known, 1.0], [low, *misses, high])
    return [float(one) for one in np.clip(projected + missed, 0.0, float(REGULATION_MINUTES))]


def drawn_minutes(projected: float, misses: Sequence[float] | None) -> tuple[float, ...]:
    """``DRAWS`` numbers of minutes a player projected for ``projected`` may play, each as likely as
    the next, with his projected minutes as their mean. With no misses known, or none projected,
    there is the one."""
    if misses is None or projected <= 0:
        return (projected,)
    drawn = minutes_at(projected, misses, [(place + 0.5) / DRAWS for place in range(DRAWS)])
    mean = sum(drawn) / DRAWS
    if mean <= 0:
        return (projected,)
    return tuple(round(min(one * projected / mean, float(REGULATION_MINUTES)), DECIMALS) for one in drawn)


def count_chances(minutes: Sequence[float], rate: float, spread: float, growth: float) -> tuple[float, ...]:
    """The chance of each whole count, from none up, for a player who does ``rate`` of it a minute
    and is as likely to play each of ``minutes``. A count expected to be m has a squared miss of
    ``spread * m + growth * m**2`` on average, and never less than m, which is a Poisson count's."""
    means = np.maximum(rate * np.asarray(minutes, dtype=float), 1e-12)[:, None]
    squared = np.maximum(spread * means + growth * means**2, means)
    top = math.ceil(float(means.max()) + _SPREADS_KEPT * math.sqrt(float(squared.max())) + 10)
    wider = squared - means
    plain = wider <= 1e-9 * means
    # A negative binomial count with this size and mean has that squared miss.
    size = np.where(plain, 1.0, means**2 / np.where(plain, 1.0, wider))
    counts = np.arange(top, dtype=float)[None, :]
    step = np.where(
        plain,
        np.log(means) - np.log(counts + 1),
        np.log(counts + size) - np.log(counts + 1) + np.log(means / (size + means)),
    )
    start = np.where(plain, -means, size * np.log(size / (size + means)))
    chances = np.exp(np.concatenate([start, start + np.cumsum(step, axis=1)], axis=1)).mean(axis=0)
    return tuple(float(chance) for chance in chances / chances.sum())


def middle(chances: Sequence[float], share: float) -> tuple[float, float]:
    """The ends of the middle ``share`` of a count's chances, with the chance of each whole count
    spread evenly from half below it to half above."""
    below = np.concatenate([[0.0], np.cumsum(chances)])

    def at(part: float) -> float:
        count = min(int(np.searchsorted(below, part, side="right")) - 1, len(chances) - 1)
        within = (part - below[count]) / chances[count] if chances[count] > 0 else 0.0
        return round(count - 0.5 + min(max(float(within), 0.0), 1.0), DECIMALS)

    return at((1 - share) / 2), at((1 + share) / 2)


@dataclass(frozen=True)
class PlayerRanges:
    """What one player's line may be if he plays: his projected minutes, how far his minutes fall
    from them at each of ``MISS_PERCENTS`` where the context has it, and the chance of each count of
    each statistic it has a rate and a spread for, from none up. ``parts`` has what each of those
    statistics' chances were made of besides the minutes: his rate, and the league's spread and
    growth of the count."""

    team_id: int
    player_id: int
    minutes: float
    misses: tuple[float, ...] | None
    chances: dict[str, tuple[float, ...]]
    parts: dict[str, tuple[float, float, float]] = field(default_factory=dict)

    def middle(self, stat: str, share: float) -> tuple[float, float] | None:
        """The ends of the middle ``share`` of what he may do in one statistic, or of his minutes.
        None where the context didn't have what it takes."""
        if stat == MINUTES:
            if self.misses is None:
                return None
            low, high = minutes_at(self.minutes, self.misses, [(1 - share) / 2, (1 + share) / 2])
            return round(low, DECIMALS), round(high, DECIMALS)
        return middle(self.chances[stat], share) if stat in self.chances else None


def player_ranges(context: Context) -> list[PlayerRanges]:
    """The ranges of each player the baseline gives minutes, in the order of team and player."""
    league = {value.name: value.number for value in context.of("B1") if value.player_id is None}
    box = {(value.name, value.player_id): value.number for value in context.of("C12")}
    found = []
    for player in player_minutes(context):
        band = miss_band(player.minutes)
        listed = [league.get(miss_at(band, percent)) for percent in MISS_PERCENTS]
        known = [miss for miss in listed if miss is not None]
        misses = tuple(known) if len(known) == len(listed) else None
        drawn = drawn_minutes(player.minutes, misses)
        chances, parts = {}, {}
        for stat in STATS:
            rate = box.get((rate_of(stat), player.player_id))
            spread, growth = box.get((spread_of(stat), None)), box.get((growth_of(stat), None))
            if rate is not None and spread is not None and growth is not None:
                chances[stat] = count_chances(drawn, rate, spread, growth)
                parts[stat] = (rate, spread, growth)
        found.append(PlayerRanges(player.team_id, player.player_id, player.minutes, misses, chances, parts))
    return found
