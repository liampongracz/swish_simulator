"""The baseline's ranges: the minutes a player may play, the chance of each count, and their middle."""

import math

import numpy as np
import pytest

from swish.features import Value
from swish.features.box_rates import growth_of, rate_of, spread_of
from swish.features.minutes import MISS_PERCENTS, miss_at
from swish.models import count_chances, drawn_minutes, player_ranges
from swish.models.ranges import DRAWS, middle, minutes_at
from tests.features.helpers import LAKERS
from tests.models.test_baseline import context, roster

# Misses that run evenly from 9 minutes under to 9 over: a minute for every five percent.
EVEN = tuple((percent - 50) / 5.0 for percent in MISS_PERCENTS)


def mean_and_spread(chances: tuple[float, ...]) -> tuple[float, float]:
    counts = np.arange(len(chances))
    mean = float((counts * chances).sum())
    return mean, float(((counts - mean) ** 2 * chances).sum())


def test_the_minutes_at_a_share_of_games_are_the_projected_plus_the_miss_there() -> None:
    assert minutes_at(30.0, EVEN, [0.25, 0.5, 0.75]) == [25.0, 30.0, 35.0]
    # Between two percents the miss is on the line between them, and past the ends on the line
    # through the last two.
    assert minutes_at(30.0, EVEN, [0.12, 0.0, 1.0]) == pytest.approx([22.4, 20.0, 40.0])
    # No one plays less than none or more than the whole game.
    assert minutes_at(4.0, EVEN, [0.05, 0.5]) == [0.0, 4.0]
    assert minutes_at(44.0, EVEN, [0.5, 0.95]) == [44.0, 48.0]


def test_the_minutes_drawn_are_as_likely_as_each_other_and_keep_the_projected_as_their_mean() -> None:
    drawn = drawn_minutes(30.0, EVEN)
    # The middle of each twentieth of the games: 2.5 percent, 7.5 percent and so on.
    assert len(drawn) == DRAWS and drawn[0] == 20.5 and drawn[-1] == 39.5
    assert sum(drawn) / DRAWS == pytest.approx(30.0)
    # A player near the floor can't miss far below it, so the draws are moved to keep his mean.
    low = drawn_minutes(4.0, EVEN)
    assert low[0] == 0.0 and sum(low) / DRAWS == pytest.approx(4.0, abs=1e-5)
    # With no misses known, or no minutes, there is the one.
    assert drawn_minutes(30.0, None) == (30.0,) and drawn_minutes(0.0, EVEN) == (0.0,)


def test_a_counts_chances_have_the_mean_and_the_spread_asked_for() -> None:
    # 30 minutes at 0.7 points a minute: 21 expected, with a squared miss of 2.2 * 21 + 0.01 * 441.
    chances = count_chances((30.0,), 0.7, 2.2, 0.01)
    assert sum(chances) == pytest.approx(1.0)
    mean, spread = mean_and_spread(chances)
    assert mean == pytest.approx(21.0, abs=1e-4) and spread == pytest.approx(50.61, abs=1e-2)
    # A spread no wider than the count expected is a Poisson count's.
    blocks = count_chances((30.0,), 0.03, 1.0, 0.0)
    assert blocks[:3] == pytest.approx(
        [math.exp(-0.9) * 0.9**count / math.factorial(count) for count in range(3)]
    )
    assert count_chances((30.0,), 0.03, 0.5, 0.0) == pytest.approx(blocks)
    # A player with no rate at all has no count but none.
    assert count_chances((30.0,), 0.0, 1.0, 0.0)[0] == pytest.approx(1.0)


def test_minutes_that_may_differ_widen_a_count() -> None:
    steady = count_chances((30.0,), 0.7, 1.0, 0.0)
    moving = count_chances((20.0, 40.0), 0.7, 1.0, 0.0)
    mean, spread = mean_and_spread(moving)
    # The same 21 expected, and the spread of a Poisson count plus that of the two means, 14 and 28.
    assert mean == pytest.approx(21.0, abs=1e-4) and spread == pytest.approx(21.0 + 49.0, abs=1e-2)
    assert spread > mean_and_spread(steady)[1]


def test_the_middle_of_a_counts_chances_ends_between_whole_counts() -> None:
    # Counts of 0, 1, 2 and 3, each as likely: the middle half runs from the middle of 1 to that of 2.
    assert middle((0.25, 0.25, 0.25, 0.25), 0.5) == (0.5, 2.5)
    assert middle((0.25, 0.25, 0.25, 0.25), 0.8) == (-0.1, 3.1)
    # A count that is nearly always none: the middle half is the middle half of none's own width.
    assert middle((1.0,), 0.5) == (-0.25, 0.25)
    low, high = middle((0.9, 0.1), 0.8)
    assert low == pytest.approx(-0.5 + 1 / 9) and high == pytest.approx(0.5)


def values(player: int, **rates: float) -> list[Value]:
    return [
        Value("C12", rate_of(stat), team_id=LAKERS, player_id=player, number=number)
        for stat, number in rates.items()
    ]


def league(
    misses: tuple[float, ...] = EVEN, band: str = "28_or_more", **spreads: tuple[float, float]
) -> list[Value]:
    found = [
        Value("B1", miss_at(band, percent), number=miss)
        for percent, miss in zip(MISS_PERCENTS, misses, strict=True)
    ]
    for stat, (spread, growth) in spreads.items():
        found.append(Value("C12", spread_of(stat), number=spread))
        found.append(Value("C12", growth_of(stat), number=growth))
    return found


def test_a_players_ranges_are_made_of_his_minutes_his_rates_and_the_leagues_spreads() -> None:
    # Eight Lakers of 30 minutes. The first scores 0.7 points a minute and has 0.1 blocks.
    made = context(
        *roster(full=30.0),
        *values(1, points=0.7, blocks=0.1, assists=0.2),
        *league(points=(2.2, 0.01), blocks=(1.0, 0.0)),
    )
    ranges = {player.player_id: player for player in player_ranges(made)}
    first = ranges[1]
    assert (first.team_id, first.minutes, first.misses) == (LAKERS, 30.0, EVEN)
    # His minutes' middle half and middle four fifths are the misses a quarter and a tenth from each end.
    assert first.middle("minutes", 0.5) == (25.0, 35.0)
    assert first.middle("minutes", 0.8) == (22.0, 38.0)
    # Points and blocks have a rate and a spread. Assists have no spread, and rebounds no rate.
    assert set(first.chances) == {"points", "blocks"}
    assert first.chances["points"] == count_chances(drawn_minutes(30.0, EVEN), 0.7, 2.2, 0.01)
    assert first.middle("points", 0.5) == middle(first.chances["points"], 0.5)
    low, high = first.middle("points", 0.8) or (0.0, 0.0)
    assert (
        low < 21 - 5
        and high > 21 + 5
        and mean_and_spread(first.chances["points"])[0] == pytest.approx(21, abs=0.01)
    )
    assert first.middle("assists", 0.5) is None and first.middle("rebounds", 0.5) is None
    # A teammate with no rate has his minutes' range and no count.
    assert ranges[2].chances == {} and ranges[2].middle("minutes", 0.5) == (25.0, 35.0)


def test_without_the_misses_of_his_band_a_count_is_drawn_at_his_projected_minutes() -> None:
    made = context(
        *roster(full=30.0),
        *values(1, points=0.7),
        *league(band="20_to_27", points=(2.2, 0.01)),
    )
    first = player_ranges(made)[0]
    assert first.misses is None and first.middle("minutes", 0.5) is None
    assert first.chances["points"] == count_chances((30.0,), 0.7, 2.2, 0.01)
