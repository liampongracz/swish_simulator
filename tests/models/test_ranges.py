"""The baseline's ranges: the minutes a player may play, the chance of each count, and their middle."""

import math

import numpy as np
import pytest

from swish.features import Value
from swish.features.box_rates import AT_A_TIME, growth_of, in_of, lift_of, rate_of, spread_of
from swish.features.minutes import MISS_PERCENTS, miss_at
from swish.models import Made, count_chances, drawn_minutes, made_of, player_ranges
from swish.models.ranges import DRAWS, middle, minutes_at, minutes_between, scale_of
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
    # The middle of each hundredth of the games: half a percent, a percent and a half and so on.
    assert len(drawn) == DRAWS == 100 and drawn[0] == 20.1 and drawn[-1] == 39.9
    assert sum(drawn) / DRAWS == pytest.approx(30.0)
    # A player near the floor can't miss far below it, so the draws are moved to keep his mean.
    low = drawn_minutes(4.0, EVEN)
    assert low[0] == 0.0 and sum(low) / DRAWS == pytest.approx(4.0, abs=1e-5)
    # One near a whole game can't miss far above it. The draws held at 48 minutes stay there, and
    # the rest are moved up for all of them to keep his mean.
    high = drawn_minutes(44.0, EVEN)
    assert high[-1] == 48.0 and sum(high) / DRAWS == pytest.approx(44.0, abs=1e-5)
    assert all(one <= 48.0 for one in high) and list(high) == sorted(high)
    # With no misses known, or no minutes, there is the one.
    assert drawn_minutes(30.0, None) == (30.0,) and drawn_minutes(0.0, EVEN) == (0.0,)


def test_minutes_are_moved_to_a_mean_by_one_number_with_the_hold_at_a_whole_game_counted_in() -> None:
    assert scale_of([10.0, 20.0], 15.0) == 1.0 and scale_of([10.0, 20.0], 30.0) == 2.0
    # At a mean of 40 the 20 is held at 48, and the 10 goes to 32 for the two to average 40.
    assert scale_of([10.0, 20.0], 40.0) == 3.2
    assert scale_of([10.0, 20.0], 48.0) == 4.8
    # Nothing moves minutes of none, and nothing brings a mean past a whole game or below none.
    assert scale_of([0.0, 0.0], 5.0) is None and scale_of([10.0, 20.0], 49.0) is None
    assert scale_of([10.0, 20.0], -5.0) is None
    assert scale_of([10.0, 20.0], 0.0) == 0.0 and scale_of([], 5.0) is None


def test_minutes_of_none_are_never_scaled_up_to_a_mean_the_rest_cant_reach() -> None:
    # Half the numbers are none. The other half at a whole game each average 24, so 30 can't be had.
    # Before the follow-up review the sum of what was left was kept by taking each number off it,
    # which left about 1e-14 where there was none, and that was scaled by 1e16 to make the mean.
    drawn = [1.3] * 50 + [0.0] * 50
    assert scale_of(drawn, 30.0) is None
    # The most they can average is had with every one of them at a whole game.
    most = scale_of(drawn, 24.0)
    assert most is not None and most == pytest.approx(48.0 / 1.3)
    assert sum(min(one * most, 48.0) for one in drawn) / 100 == pytest.approx(24.0)


@pytest.mark.parametrize("last", [41.9, 11.7, 29.7])
def test_a_mean_of_a_whole_game_is_reached_though_the_division_rounds_past_it(last: float) -> None:
    # Ninety-nine at a whole game and one short of it: the one is scaled to a whole game. 48 over
    # the one, times the one, can come out a last digit above 48, which read as past the hold and
    # gave None before the follow-up review.
    by = scale_of([48.0] * 99 + [last], 48.0)
    assert by == pytest.approx(48.0 / last)


@pytest.mark.parametrize("projected", [2.0, 4.0, 30.0, 44.0, 47.0])
def test_the_range_of_a_players_minutes_is_of_the_minutes_his_counts_are_drawn_over(
    projected: float,
) -> None:
    drawn = drawn_minutes(projected, EVEN)
    for share in (0.5, 0.8):
        low, high = minutes_between(projected, EVEN, share)
        # The end at a tenth of his games lies between the draws either side of it: the tenth
        # draw is the middle of the hundredth just below, and the eleventh of the one just above.
        under, over = round(DRAWS * (1 - share) / 2), round(DRAWS * (1 + share) / 2)
        assert drawn[under - 1] <= low <= drawn[under]
        assert drawn[over - 1] <= high <= drawn[over]
    # Away from both ends nothing is moved, and the range is the misses' own.
    assert minutes_between(30.0, EVEN, 0.8) == (22.0, 38.0)


def test_a_low_players_range_of_minutes_tops_out_below_what_his_misses_alone_would_give() -> None:
    # Projected for 4 minutes, he can't play less than none, so the minutes his misses give average
    # more than 4, and all are moved down to keep his mean. The top of his range comes down with
    # them. Before the review the range was read off the misses unmoved, and so off other minutes
    # than his counts were drawn over.
    low, high = minutes_between(4.0, EVEN, 0.8)
    unmoved = minutes_at(4.0, EVEN, [0.9])[0]
    assert unmoved == 12.0 and (low, high) == (0.0, 9.795918)


def test_a_counts_chances_have_the_mean_and_the_spread_asked_for() -> None:
    # 21 expected, with a squared miss of 2.2 * 21 + 0.01 * 441.
    chances = count_chances((21.0,), 2.2, 0.01)
    assert sum(chances) == pytest.approx(1.0)
    mean, spread = mean_and_spread(chances)
    assert mean == pytest.approx(21.0, abs=1e-4) and spread == pytest.approx(50.61, abs=1e-2)
    # A spread no wider than the count expected is a Poisson count's.
    blocks = count_chances((0.9,), 1.0, 0.0)
    assert blocks[:3] == pytest.approx(
        [math.exp(-0.9) * 0.9**count / math.factorial(count) for count in range(3)]
    )
    assert count_chances((0.9,), 0.5, 0.0) == pytest.approx(blocks)
    # A player with nothing expected has no count but none.
    assert count_chances((0.0,), 1.0, 0.0)[0] == pytest.approx(1.0)


def test_minutes_that_may_differ_widen_a_count() -> None:
    steady = count_chances((21.0,), 1.0, 0.0)
    moving = count_chances((14.0, 28.0), 1.0, 0.0)
    mean, spread = mean_and_spread(moving)
    # The same 21 expected, and the spread of a Poisson count plus that of the two means, 14 and 28.
    assert mean == pytest.approx(21.0, abs=1e-4) and spread == pytest.approx(21.0 + 49.0, abs=1e-2)
    assert spread > mean_and_spread(steady)[1]


def test_a_count_made_more_than_one_at_a_time_keeps_its_mean_and_spread_and_is_none_more_often() -> None:
    # Four points expected, with a squared miss of 2.4 * 4 + 0.05 * 16.
    one_by_one = count_chances((4.0,), 2.4, 0.05)
    # A fifth of the makes are free throws, half are twos and three tenths threes.
    lumped = count_chances((4.0,), 2.4, 0.05, (0.2, 0.5, 0.3))
    assert sum(lumped) == pytest.approx(1.0)
    mean, spread = mean_and_spread(lumped)
    assert mean == pytest.approx(4.0, abs=1e-6) and spread == pytest.approx(10.4, abs=1e-6)
    assert mean_and_spread(one_by_one)[1] == pytest.approx(10.4, abs=1e-3)
    # A make is worth 2.1, so 4 points are 1.905 makes, and a scorer of 4 has none far more often.
    assert lumped[0] > 1.5 * one_by_one[0]
    # No make is worth more than three, so the chance of one point is a single free throw's.
    assert lumped[1] < one_by_one[1]

    # With Poisson makes the chances are those worked out by hand. Makes of 1 on average, each a
    # one or a two as likely as not: none is e to the minus 1, one point is one make worth one, and
    # two points are one make worth two or two makes worth one each.
    spread_of_poisson_makes = (0.5 * 1 + 0.5 * 4) / 1.5
    by_hand = count_chances((1.5,), spread_of_poisson_makes, 0.0, (0.5, 0.5))
    none = math.exp(-1.0)
    assert by_hand[:3] == pytest.approx([none, none * 0.5, none * (0.5 + 0.25 / 2)], abs=1e-9)
    # A spread narrower than Poisson makes would give is theirs.
    assert count_chances((1.5,), 1.0, 0.0, (0.5, 0.5)) == pytest.approx(by_hand)
    # And makes that are all worth one are a count made one at a time.
    assert count_chances((4.0, 9.0), 1.6, 0.05, (1.0, 0.0)) == pytest.approx(
        count_chances((4.0, 9.0), 1.6, 0.05), abs=1e-8
    )


def test_a_lift_has_a_count_grow_faster_than_the_minutes_and_keeps_its_mean() -> None:
    drawn = (10.0, 20.0, 30.0)
    plain = made_of(drawn, 20.0, 0.5, 2.0, 0.05)
    assert plain == Made(0.5, 2.0, 0.05, 0.0, 20.0, 1.0, (1.0,))
    assert plain.expected(drawn) == pytest.approx([5.0, 10.0, 15.0])
    # With a lift of 1 a count grows as the square of the minutes: 0.5 * 10 * 10 / 20 and so on,
    # which are 2.5, 10 and 22.5, and are levelled to keep their mean at 10.
    lifted = made_of(drawn, 20.0, 0.5, 2.0, 0.05, 1.0)
    level = 30.0 / 35.0
    assert lifted.level == pytest.approx(level, abs=1e-6)
    assert lifted.expected(drawn) == pytest.approx([2.5 * level, 10 * level, 22.5 * level], abs=1e-5)
    assert lifted.expected(drawn).mean() == pytest.approx(10.0, abs=1e-5)
    assert mean_and_spread(lifted.chances(drawn))[1] > mean_and_spread(plain.chances(drawn))[1]
    # A lift below none has it grow slower.
    slower = made_of(drawn, 20.0, 0.5, 2.0, 0.05, -0.5)
    assert slower.expected(drawn)[0] > 5.0 > slower.expected(drawn)[2] / 3
    # Minutes under one count as one, so a player projected for none isn't lifted without end.
    assert made_of((0.0, 0.5), 0.2, 0.5, 2.0, 0.05, 1.0).expected((0.5,)) == pytest.approx([0.25])
    # What a count is made of comes back from its numbers.
    assert ("rate", "spread", "growth", "lift", "minutes", "level", *AT_A_TIME) == Made.NAMES
    assert Made.of(lifted.numbers()) == lifted
    points = Made(0.5, 2.0, 0.05, sizes=(0.2, 0.5, 0.3))
    assert points.numbers()[-3:] == (0.2, 0.5, 0.3) and Made.of(points.numbers()) == points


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
    misses: tuple[float, ...] = EVEN, band: str = "28_or_more", **spreads: tuple[float, ...]
) -> list[Value]:
    """The league's misses of minutes, and for each statistic named its spread and growth, and its
    lift where a third number is given."""
    found = [
        Value("B1", miss_at(band, percent), number=miss)
        for percent, miss in zip(MISS_PERCENTS, misses, strict=True)
    ]
    for stat, (spread, growth, *lift) in spreads.items():
        found.append(Value("C12", spread_of(stat), number=spread))
        found.append(Value("C12", growth_of(stat), number=growth))
        found.extend(Value("C12", lift_of(stat), number=one) for one in lift)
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
    drawn = drawn_minutes(30.0, EVEN)
    assert first.chances["points"] == count_chances([0.7 * minutes for minutes in drawn], 2.2, 0.01)
    assert first.parts["points"] == Made(0.7, 2.2, 0.01, 0.0, 30.0, 1.0, (1.0,))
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
    assert first.chances["points"] == count_chances((21.0,), 2.2, 0.01)


def test_the_leagues_lift_and_the_shares_of_its_makes_go_into_a_players_chances() -> None:
    sizes = (0.2, 0.5, 0.3)
    made = context(
        *roster(full=30.0),
        *values(1, points=0.7, blocks=0.1),
        *league(points=(2.2, 0.01, 0.4), blocks=(1.0, 0.0)),
        *(
            Value("C12", in_of("points", size), number=share)
            for size, share in zip(AT_A_TIME, sizes, strict=True)
        ),
    )
    first, drawn = player_ranges(made)[0], drawn_minutes(30.0, EVEN)
    points = first.parts["points"]
    assert (points.lift, points.minutes, points.sizes) == (0.4, 30.0, sizes) and points.level < 1.0
    assert points == made_of(drawn, 30.0, 0.7, 2.2, 0.01, 0.4, sizes)
    assert first.chances["points"] == count_chances(points.expected(drawn), 2.2, 0.01, sizes)
    assert mean_and_spread(first.chances["points"])[0] == pytest.approx(21.0, abs=1e-3)
    # The lift and the lumps both widen what the points may be.
    plain = count_chances([0.7 * minutes for minutes in drawn], 2.2, 0.01)
    assert mean_and_spread(first.chances["points"])[1] > mean_and_spread(plain)[1]
    # Blocks have neither, and only some of the three shares are no shares.
    assert first.parts["blocks"] == Made(0.1, 1.0, 0.0, 0.0, 30.0, 1.0, (1.0,))
    partly = context(
        *roster(full=30.0),
        *values(1, points=0.7),
        *league(points=(2.2, 0.01)),
        Value("C12", in_of("points", "ones"), number=0.2),
    )
    assert player_ranges(partly)[0].parts["points"].sizes == (1.0,)
