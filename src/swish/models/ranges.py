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
   about as many: the miss at every fifth percent of the games, and at each percent of the
   lowest five and the highest. Added to his minutes, and held between none and a whole game, they
   give the minutes he may play. ``DRAWS`` of them, each as likely as the next, stand in for the
   rest, moved together so that their mean is his minutes. The range of his minutes is read off
   the same minutes, moved the same way.
3. At each of those minutes the count expected is his rate (C12) times them. Where the league has
   a lift for the statistic (C12), a count grows faster or slower than the minutes do: it is also
   multiplied by the minutes over his projected minutes, to the power of the lift. The counts
   expected are then moved together so that their mean is still his rate times his minutes.
4. Around a count expected to be m, the count falls with a squared miss of
   ``spread * m + growth * m**2`` on average, which are the league's two numbers for the statistic
   (C12). The chance of each whole count is the negative binomial's with that mean and spread, or
   the Poisson's where the spread is no wider than its own.
5. Points are not made one at a time. Where the league has the shares of its makes worth one, two
   and three (C12), it is the number of makes that is negative binomial, each make is worth one of
   the three with those chances, and the makes are as many and as spread as give the points the
   mean and the squared miss of step 4.
6. The chance of a count is its mean chance over the minutes of step 2.

A range is the middle of those chances: the 50 percent range leaves a quarter of them below it and a
quarter above. A count is a whole number, so its chance is spread evenly from half below it to half
above, and a range's ends fall between whole numbers.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import ClassVar

import numpy as np

from swish.features import Context
from swish.features.box_rates import (
    AT_A_TIME,
    STATS,
    growth_of,
    in_of,
    lift_of,
    past_usual,
    rate_of,
    spread_of,
)
from swish.features.minutes import MISS_PERCENTS, miss_at, miss_band
from swish.models.baseline import REGULATION_MINUTES, player_minutes

# The minutes a player may play are stood in for by this many, each as likely as the next: the
# middle of each hundredth of his games. Twenty left the lowest and highest at 2.5 and 97.5 percent,
# and on 2024-25 the minutes played were spread a tenth wider than those, which cost the counts.
DRAWS = 100
# The ranges the baseline is held to: the middle half of what may happen, and the middle four fifths.
RANGES = (0.5, 0.8)
MINUTES = "minutes"
DECIMALS = 6
# The chances of the counts above this many spreads past the highest count expected are left out.
_SPREADS_KEPT = 8.0
# A count made one at a time.
ONE_AT_A_TIME = (1.0,)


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


# A product within this of a whole game is at a whole game: the last digit of a division and a
# multiplication can land either side of it. Whoever scales by the number holds each to a whole game.
_AT_THE_HOLD = 1e-9


def scale_of(minutes: Sequence[float], mean: float) -> float | None:
    """The number to multiply each of some numbers of minutes by, each then held to a whole game,
    for their mean to be ``mean``. None where they can't be brought to it: where the mean asked for
    is below none, or is more than a whole game for each of those above none gives."""
    if mean < 0:
        return None
    top = float(REGULATION_MINUTES)
    ordered = sorted(minutes, reverse=True)
    for place, most in enumerate(ordered):
        if most <= 0:
            # Every number above none is held at a whole game and the mean is still short.
            return None
        # With every number before this one held at a whole game, the rest are scaled alike. They
        # are added up afresh each time: taking the largest off a running total left a little
        # behind where the rest were none, and the little was then scaled up to the mean.
        by = (mean * len(ordered) - top * place) / math.fsum(ordered[place:])
        if by * most <= top + _AT_THE_HOLD:
            return by
    return None


def _drawn(projected: float, misses: Sequence[float]) -> tuple[list[float], float] | None:
    """The minutes at the middle of each of ``DRAWS`` equal shares of a player's games, lowest
    first, as the misses give them, with the number that moves them together so that their mean is
    his projected minutes. None where nothing moves them to it."""
    drawn = minutes_at(projected, misses, [(place + 0.5) / DRAWS for place in range(DRAWS)])
    by = scale_of(drawn, projected)
    return None if by is None else (drawn, by)


def drawn_minutes(projected: float, misses: Sequence[float] | None) -> tuple[float, ...]:
    """``DRAWS`` numbers of minutes a player projected for ``projected`` may play, each as likely as
    the next, with his projected minutes as their mean. With no misses known, or none projected,
    there is the one.

    The minutes the misses give are moved together by one number, each then held to a whole game.
    The number is the one that leaves their mean at his projected minutes with the hold counted
    in, so a player projected for most of a game keeps his mean too.
    """
    moved = None if misses is None or projected <= 0 else _drawn(projected, misses)
    if moved is None:
        return (projected,)
    drawn, by = moved
    return tuple(round(min(one * by, float(REGULATION_MINUTES)), DECIMALS) for one in drawn)


def minutes_between(projected: float, misses: Sequence[float], share: float) -> tuple[float, float]:
    """The ends of the middle ``share`` of the minutes a player projected for ``projected`` may
    play: the minutes at those two shares of his games, moved as ``drawn_minutes`` moves its own,
    so that the range of his minutes is of the same minutes his counts are worked out over."""
    ends = minutes_at(projected, misses, [(1 - share) / 2, (1 + share) / 2])
    moved = _drawn(projected, misses) if projected > 0 else None
    by = 1.0 if moved is None else moved[1]
    low, high = (min(end * by, float(REGULATION_MINUTES)) for end in ends)
    return round(low, DECIMALS), round(high, DECIMALS)


def count_chances(
    means: Sequence[float] | np.ndarray, spread: float, growth: float, sizes: Sequence[float] = ONE_AT_A_TIME
) -> tuple[float, ...]:
    """The chance of each whole count, from none up, for a player as likely to be expected each of
    ``means``. A count expected to be m has a squared miss of ``spread * m + growth * m**2`` on
    average, and never less than m, which is a Poisson count's.

    ``sizes`` is for a count that isn't made one at a time: the share of its makes worth one, worth
    two and so on. The number of makes is then the negative binomial or Poisson one, and never
    spread less than a Poisson number of them is.
    """
    expected = np.maximum(np.asarray(means, dtype=float), 1e-12)[:, None]
    shares = np.asarray(sizes, dtype=float) / float(np.sum(sizes))
    worth = np.arange(1, len(shares) + 1, dtype=float)
    # What a make is worth on average, and what a point comes with on average.
    each = float((shares * worth).sum())
    lump = float((shares * worth**2).sum()) / each
    squared = np.maximum(spread * expected + growth * expected**2, lump * expected)
    top = math.ceil(float(expected.max()) + _SPREADS_KEPT * math.sqrt(float(squared.max())) + 10)
    made = expected / each
    # How much wider than a Poisson number of makes theirs is.
    wider = (squared - lump * expected) / each**2
    plain = wider <= 1e-9 * made
    # A negative binomial count with this size and mean has that squared miss.
    size = np.where(plain, 1.0, made**2 / np.where(plain, 1.0, wider))
    if len(shares) == 1:
        counts = np.arange(top, dtype=float)[None, :]
        step = np.where(
            plain,
            np.log(made) - np.log(counts + 1),
            np.log(counts + size) - np.log(counts + 1) + np.log(made / (size + made)),
        )
        start = np.where(plain, -made, size * np.log(size / (size + made)))
        chances = np.exp(np.concatenate([start, start + np.cumsum(step, axis=1)], axis=1)).mean(axis=0)
    else:
        # The chances of a sum of makes, each worth one of a few numbers, come from the two's
        # generating functions: the makes' at the worth's, read at each turn of a circle wide
        # enough to hold every count kept.
        turns = np.exp(-2j * np.pi * np.arange(top + 1) / (top + 1))
        of_a_make = (shares[:, None] * turns[None, :] ** worth[:, None]).sum(axis=0)[None, :]
        of_makes = np.where(
            plain, np.exp(made * (of_a_make - 1)), np.exp(-size * np.log1p(made / size * (1 - of_a_make)))
        )
        chances = np.maximum(np.fft.ifft(of_makes, axis=1).real, 0.0).mean(axis=0)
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
class Made:
    """What the chances of one statistic of one player are made of besides the minutes he may play:
    his rate for each minute, the league's spread and growth of the count, its lift, his projected
    minutes, which the lift sets the minutes played against, the level that keeps the mean of the
    counts expected at his rate times those, and the shares of the makes worth one, two and three."""

    rate: float
    spread: float
    growth: float
    lift: float = 0.0
    minutes: float = 0.0
    level: float = 1.0
    sizes: tuple[float, ...] = ONE_AT_A_TIME

    # The names of ``numbers``, in its order.
    NAMES: ClassVar[tuple[str, ...]] = ("rate", "spread", "growth", "lift", "minutes", "level", *AT_A_TIME)

    def expected(self, minutes: Sequence[float]) -> np.ndarray:
        """The count expected of him at each of some numbers of minutes played."""
        played = np.asarray(minutes, dtype=float)
        if self.lift == 0:
            return self.rate * played
        return self.rate * self.level * played * np.exp(self.lift * past_usual(played, self.minutes))

    def chances(self, minutes: Sequence[float]) -> tuple[float, ...]:
        """The chance of each whole count, from none up, were he as likely to play each of
        ``minutes``."""
        return count_chances(self.expected(minutes), self.spread, self.growth, self.sizes)

    def numbers(self) -> tuple[float, ...]:
        """Everything here as plain numbers, in the order of ``NAMES``."""
        sizes = (*self.sizes, *(0.0 for _ in AT_A_TIME))[: len(AT_A_TIME)]
        return (self.rate, self.spread, self.growth, self.lift, self.minutes, self.level, *sizes)

    @classmethod
    def of(cls, numbers: Sequence[float]) -> "Made":
        """What ``numbers`` gave, put back together."""
        rate, spread, growth, lift, minutes, level, *sizes = numbers
        while len(sizes) > 1 and sizes[-1] == 0:
            sizes.pop()
        return cls(rate, spread, growth, lift, minutes, level, tuple(sizes))


def made_of(
    drawn: Sequence[float],
    minutes: float,
    rate: float,
    spread: float,
    growth: float,
    lift: float = 0.0,
    sizes: Sequence[float] = ONE_AT_A_TIME,
) -> Made:
    """What one statistic's chances are made of for a player projected for ``minutes`` who may play
    each of ``drawn``, with the level that keeps the mean of the counts expected over ``drawn`` at
    his rate times their mean."""
    plain = Made(rate, spread, growth, lift, minutes, 1.0, tuple(sizes))
    if lift == 0 or rate <= 0:
        return plain
    lifted = float(plain.expected(drawn).sum())
    return plain if lifted <= 0 else replace(plain, level=round(rate * sum(drawn) / lifted, DECIMALS))


@dataclass(frozen=True)
class PlayerRanges:
    """What one player's line may be if he plays: his projected minutes, how far his minutes fall
    from them at each of ``MISS_PERCENTS`` where the context has it, and the chance of each count of
    each statistic it has a rate and a spread for, from none up. ``parts`` has what each of those
    statistics' chances were made of besides the minutes."""

    team_id: int
    player_id: int
    minutes: float
    misses: tuple[float, ...] | None
    chances: dict[str, tuple[float, ...]]
    parts: dict[str, Made] = field(default_factory=dict)

    def middle(self, stat: str, share: float) -> tuple[float, float] | None:
        """The ends of the middle ``share`` of what he may do in one statistic, or of his minutes.
        None where the context didn't have what it takes."""
        if stat == MINUTES:
            if self.misses is None:
                return None
            return minutes_between(self.minutes, self.misses, share)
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
                lift = box.get((lift_of(stat), None)) or 0.0
                shares = [box.get((in_of(stat, size), None)) for size in AT_A_TIME]
                sizes = tuple(share for share in shares if share is not None)
                parts[stat] = made_of(
                    drawn, player.minutes, rate, spread, growth, lift,
                    sizes if len(sizes) == len(AT_A_TIME) else ONE_AT_A_TIME,
                )  # fmt: skip
                chances[stat] = parts[stat].chances(drawn)
        found.append(PlayerRanges(player.team_id, player.player_id, player.minutes, misses, chances, parts))
    return found
