"""Scores: the losses, and one version set against another by resampling the game dates."""

import math
from datetime import date

import pytest

from swish.backtest import (
    BacktestError,
    Scored,
    absolute_error,
    calibration,
    compare_by_date,
    counts_missing,
    log_loss,
    mean,
    signed_error,
)
from swish.backtest.scoring import compare_sums

MONDAY, TUESDAY, WEDNESDAY = date(2026, 1, 12), date(2026, 1, 13), date(2026, 1, 14)


def row(day: date, game_id: str, projected: float, actual: float, player_id: int | None = 7) -> Scored:
    return Scored(day, game_id, "minutes", 1 if player_id else None, player_id, projected, actual)


def test_absolute_error_is_the_miss_either_way_and_its_sign_is_the_bias() -> None:
    rows = [row(MONDAY, "a", 30, 34), row(MONDAY, "b", 32, 26)]
    assert [absolute_error(one) for one in rows] == [4, 6]
    assert [signed_error(one) for one in rows] == [-4, 6]
    assert mean(rows, absolute_error) == 5.0
    assert mean(rows, signed_error) == 1.0
    assert mean([], absolute_error) is None


def test_log_loss_is_minus_the_log_of_the_probability_given_to_what_happened() -> None:
    assert log_loss(row(MONDAY, "a", 0.8, 1)) == -math.log(0.8)
    assert log_loss(row(MONDAY, "a", 0.8, 0)) == pytest.approx(-math.log(0.2))
    # A coin flip costs the same either way.
    assert log_loss(row(MONDAY, "a", 0.5, 1)) == log_loss(row(MONDAY, "a", 0.5, 0)) == math.log(2)
    # A sure miss costs a great deal, and not without limit.
    assert log_loss(row(MONDAY, "a", 0.0, 1)) == -math.log(1e-6)
    assert log_loss(row(MONDAY, "a", 1.0, 1)) == pytest.approx(1e-6, rel=1e-3)


@pytest.mark.parametrize(("projected", "actual"), [(1.2, 1), (-0.1, 0), (0.5, 0.5), (0.5, 2)])
def test_log_loss_takes_only_a_probability_and_a_result_of_0_or_1(projected: float, actual: float) -> None:
    with pytest.raises(BacktestError, match="a probability from 0 to 1 and a result of 0 or 1"):
        log_loss(row(MONDAY, "a", projected, actual))


def test_calibration_sets_the_chance_given_against_how_often_it_happened_band_by_band() -> None:
    rows = [row(MONDAY, game, 0.12, 0) for game in "abc"] + [row(MONDAY, "d", 0.18, 1)]
    rows += [row(TUESDAY, "e", 0.9, 1), row(TUESDAY, "f", 1.0, 1), row(TUESDAY, "g", 0.3, 0)]
    low, middle, top = calibration(rows)
    # Four chances of 10% to 20%, of which one came in. A band with no row is left out.
    assert (low.low, low.high, low.rows, low.happened) == (0.1, 0.2, 4, 0.25)
    assert low.given == pytest.approx(0.135)
    # A chance on the line between two bands is in the upper one, and a sure thing in the top one.
    assert (middle.low, middle.rows, middle.happened) == (0.3, 1, 0.0)
    assert (top.low, top.high, top.rows, top.given, top.happened) == (0.9, 1.0, 2, 0.95, 1.0)
    assert [band.rows for band in calibration(rows, bands=2)] == [5, 2]
    assert calibration([]) == []


def test_calibration_takes_only_probabilities() -> None:
    with pytest.raises(BacktestError, match="a probability from 0 to 1 and a result of 0 or 1"):
        calibration([row(MONDAY, "a", 30, 34)])
    with pytest.raises(BacktestError, match="1 band or more"):
        calibration([row(MONDAY, "a", 0.5, 1)], bands=0)


def chance(game_id: str, team_id: int, player_id: int, projected: float, actual: float) -> Scored:
    return Scored(MONDAY, game_id, "available", team_id, player_id, projected, actual)


def test_the_players_a_team_was_missing_are_counted_against_what_their_chances_gave() -> None:
    rows = [
        # A team of two, each given a half: a quarter for none out, a half for one and a quarter for two.
        chance("a", 1, 7, 0.5, 1),
        chance("a", 1, 8, 0.5, 0),
        # The other team in the game, with one player sure to play.
        chance("a", 2, 9, 1.0, 1),
        # A team in another game with three who were given 0.9, 0.8 and 0.5, and two of them sat.
        chance("b", 1, 7, 0.9, 0),
        chance("b", 1, 8, 0.8, 0),
        chance("b", 1, 10, 0.5, 1),
    ]
    out = counts_missing(rows, most=2)
    assert out is not None and out.teams == 3
    assert out.actual == (1 / 3, 1 / 3, 1 / 3)
    # The third team: none out is 0.9 x 0.8 x 0.5, and one out is 0.1 x 0.8 x 0.5 + 0.9 x 0.2 x 0.5
    # + 0.9 x 0.8 x 0.5. The rest is two or more.
    assert out.given == pytest.approx(((0.25 + 1 + 0.36) / 3, (0.5 + 0 + 0.49) / 3, (0.25 + 0 + 0.15) / 3))
    assert out.expected == pytest.approx((1.0 + 0.0 + 0.8) / 3) and out.happened == 1.0
    # However far the counts are kept apart, the shares add to one.
    assert sum(counts_missing(rows).given) == pytest.approx(1.0)  # type: ignore[union-attr]
    assert counts_missing([]) is None


def test_a_count_by_team_refuses_what_it_cannot_count() -> None:
    with pytest.raises(BacktestError, match="names none"):
        counts_missing([row(MONDAY, "a", 0.5, 1, player_id=None)])
    with pytest.raises(BacktestError, match="a probability from 0 to 1 and a result of 0 or 1"):
        counts_missing([row(MONDAY, "a", 30, 34)])
    with pytest.raises(BacktestError, match="1 or more"):
        counts_missing([row(MONDAY, "a", 0.5, 1)], most=0)


def test_a_model_scored_against_itself_gives_zero() -> None:
    rows = [row(MONDAY, "a", 30, 34), row(MONDAY, "b", 32, 26), row(TUESDAY, "c", 20, 21.5)]
    compared = compare_by_date(rows, rows, absolute_error)
    assert compared is not None
    assert (compared.difference, compared.low, compared.high, compared.wins) == (0.0, 0.0, 0.0, 0.0)
    assert (compared.rows, compared.dates, compared.unpaired) == (3, 2, 0)
    assert compared.new == compared.old == 11.5 / 3


def test_two_versions_are_compared_on_the_rows_both_have_by_resampling_whole_dates() -> None:
    # On Monday the new version misses by 1 and 2 where the old missed by 3 and 2. On Tuesday it
    # misses by 5 where the old missed by 4.
    new = [row(MONDAY, "a", 31, 30), row(MONDAY, "b", 32, 30), row(TUESDAY, "c", 35, 30)]
    old = [row(MONDAY, "a", 33, 30), row(MONDAY, "b", 28, 30), row(TUESDAY, "c", 26, 30)]

    compared = compare_by_date(new, old, absolute_error)

    assert compared is not None
    assert (compared.rows, compared.dates) == (3, 2)
    assert (compared.new, compared.old) == (8 / 3, 9 / 3)
    assert compared.difference == pytest.approx(-1 / 3)
    # Two dates drawn with replacement come out four ways. Monday twice: (6 - 10) / 4 = -1. One of
    # each, either way round: -1/3. Tuesday twice: (10 - 8) / 2 = +1. So the new version wins three
    # times in four, and the range runs from -1 to +1.
    assert (compared.low, compared.high) == (-1.0, 1.0)
    assert compared.wins == pytest.approx(0.75, abs=0.03)


def test_two_versions_added_up_by_date_compare_as_their_rows_do() -> None:
    new = [row(MONDAY, "a", 31, 30), row(MONDAY, "b", 32, 30), row(TUESDAY, "c", 35, 30)]
    old = [row(MONDAY, "a", 33, 30), row(MONDAY, "b", 28, 30), row(TUESDAY, "c", 26, 30)]
    by_row = compare_by_date(new, old, absolute_error)
    summed = compare_sums({MONDAY: 3.0, TUESDAY: 5.0}, {MONDAY: 5.0, TUESDAY: 4.0}, {MONDAY: 2, TUESDAY: 1})
    assert summed == by_row
    # A date with no row is passed over, and with no row at all there is nothing to compare.
    with_none = compare_sums(
        {MONDAY: 3.0, TUESDAY: 5.0, WEDNESDAY: 0.0},
        {MONDAY: 5.0, TUESDAY: 4.0, WEDNESDAY: 0.0},
        {MONDAY: 2, TUESDAY: 1, WEDNESDAY: 0},
    )
    assert with_none == by_row
    assert (
        compare_sums({}, {}, {}) is None and compare_sums({MONDAY: 0.0}, {MONDAY: 0.0}, {MONDAY: 0}) is None
    )
    with pytest.raises(BacktestError, match="different dates"):
        compare_sums({MONDAY: 3.0}, {TUESDAY: 5.0}, {MONDAY: 2})


def test_rows_only_one_version_has_are_left_out_and_counted() -> None:
    new = [row(MONDAY, "a", 31, 30), row(MONDAY, "b", 32, 30)]
    old = [row(MONDAY, "a", 33, 30), row(TUESDAY, "c", 26, 30), row(TUESDAY, "d", 26, 30)]
    compared = compare_by_date(new, old, absolute_error)
    assert compared is not None
    assert (compared.rows, compared.dates, compared.unpaired) == (1, 1, 3)
    assert (compared.new, compared.old, compared.difference) == (1.0, 3.0, -2.0)
    assert compare_by_date(new, [row(TUESDAY, "c", 26, 30)], absolute_error) is None


def test_a_row_about_a_game_and_a_row_about_a_player_in_it_are_different_rows() -> None:
    rows = [row(MONDAY, "a", 5, 3, player_id=None), row(MONDAY, "a", 31, 30, player_id=7)]
    compared = compare_by_date(rows, rows, absolute_error)
    assert compared is not None and compared.rows == 2


def test_the_same_row_twice_in_one_version_is_refused() -> None:
    twice = [row(MONDAY, "a", 31, 30), row(MONDAY, "a", 32, 30)]
    with pytest.raises(BacktestError, match="two rows for minutes in game a"):
        compare_by_date(twice, twice, absolute_error)


def test_the_same_rows_and_seed_give_the_same_range_every_time() -> None:
    days = [date(2026, 1, day) for day in range(1, 29)]
    new = [row(day, f"g{place}", 30 + place % 5, 30) for place, day in enumerate(days)]
    old = [row(day, f"g{place}", 30 + place % 7, 30) for place, day in enumerate(days)]
    first = compare_by_date(new, old, absolute_error)
    assert first == compare_by_date(list(reversed(new)), list(reversed(old)), absolute_error)
    assert first is not None
    assert first.low < first.difference < first.high
    # Another seed draws other dates, and lands near the same range.
    other = compare_by_date(new, old, absolute_error, seed=7)
    assert other is not None
    assert other.difference == first.difference
    assert other.low == pytest.approx(first.low, abs=0.2)
    assert other.high == pytest.approx(first.high, abs=0.2)
