"""The league's rates: what a set of them must hold, and the scale that fits its chance lengths to
its periods."""

import json
from dataclasses import replace

import numpy as np
import pytest

from swish.simulator.errors import SimulatorError
from swish.simulator.rates import (
    QUARTER_SECONDS,
    REBOUND_OUTCOMES,
    ZONES,
    LeagueRates,
    at_league_rates,
    chances_by,
    length_scale,
    stand_in,
)


def test_the_made_up_rates_are_a_league_of_about_the_real_ones_size() -> None:
    league = stand_in()
    assert 11.5 < league.mean_length < 13.0 and 55 < league.chances_per_quarter < 61
    assert len(league.zones) == len(ZONES) and all(
        len(line) == len(REBOUND_OUTCOMES) for line in league.rebounds
    )


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"zones": (0.5, 0.2, 0.1, 0.1, 0.2)}, "zones are shares of a whole"),
        ({"make": (0.6, 0.4, 0.4, 0.4)}, "make has 4 numbers and needs 5"),
        ({"turnover": 1.2}, "turnover is 1.2"),
        ({"free_throw": -0.1}, "free_throw is -0.1"),
        ({"team_turnover": 0.6, "lost": 0.4}, "No chance of the league is ended by a player"),
        ({"lengths": (0.5, 0.4)}, "chance lengths are shares of a whole"),
        ({"lengths": (1.0, 0.0)}, "takes no time"),
        ({"chances_per_quarter": 0.0}, "holds 0.0 chances"),
        ({"trip_shots": (0.5, 0.6, 0.0)}, "trip_shots are shares of a whole"),
        ({"rebounds": stand_in().rebounds[:5]}, "need a line for each"),
        ({"rebounds": ((0.5, 0.6, 0, 0, 0, 0),) * 6}, "rebounds after a restricted_area"),
    ],
)
def test_rates_that_cant_be_a_leagues_are_refused(changed: dict[str, object], said: str) -> None:
    with pytest.raises(SimulatorError, match=said):
        replace(stand_in(), **changed)  # type: ignore[arg-type]


def test_the_chances_expected_by_a_moment_are_counted_from_the_lengths() -> None:
    # Every chance takes one second: one has ended by each second, and none before the first.
    every_second = (0.0, *([0.0] * 9), 1.0)
    assert chances_by(every_second, 3.0)[[0, 9, 10, 19, 20, 30]].tolist() == [0, 0, 1, 1, 2, 3]
    # Half take one second and half take two, so a chance takes a second and a half on average and
    # two thirds of one ends each second in the long run.
    mixed = np.zeros(21)
    mixed[[10, 20]] = 0.5
    expected = chances_by(mixed, 60.0)
    assert expected[10] == 0.5 and expected[20] == 0.5 + 0.5 + 0.25
    assert expected[600] - expected[590] == pytest.approx(2 / 3, abs=1e-6)
    # Half take no time at all. One of those is expected before the clock moves, and one more
    # after each chance that takes its second.
    with_none = (0.5, *([0.0] * 9), 0.5)
    assert chances_by(with_none, 2.0)[[0, 9, 10, 20]].tolist() == [1, 1, 3, 5]


def test_the_scale_has_a_period_hold_the_leagues_count_of_chances() -> None:
    league = stand_in()
    # The made-up league's count is what its own lengths give, so they are left as they are.
    assert length_scale(league) == pytest.approx(1.0, abs=1e-3)
    # A league whose periods hold a twentieth more chances has each of them a little shorter.
    quicker = replace(league, chances_per_quarter=league.chances_per_quarter * 1.05)
    scale = length_scale(quicker)
    assert scale == pytest.approx(1 / 1.05, abs=2e-3)
    # With the lengths scaled, the period is as long as 720 / scale seconds of unscaled chances.
    held = chances_by(quicker.lengths, QUARTER_SECONDS / scale)[-1]
    assert held == pytest.approx(quicker.chances_per_quarter, abs=0.01)


def test_lengths_and_a_count_from_different_leagues_have_no_scale() -> None:
    league = stand_in()
    for count in (league.chances_per_quarter * 1.5, league.chances_per_quarter * 0.6):
        with pytest.raises(SimulatorError, match="weren't counted from the same games"):
            length_scale(replace(league, chances_per_quarter=count))


def test_at_league_rates_every_place_holds_the_leagues() -> None:
    league = stand_in()
    rates = at_league_rates(league, 12)
    assert rates.usage.shape == (2, 12) and (rates.usage == 1.0).all() and (rates.fouling == 1.0).all()
    assert (rates.turnover == league.turnover).all() and (rates.free_throw == league.free_throw).all()
    assert rates.make.shape == (2, 12, 5) and rates.make[1, 7].tolist() == list(league.make)
    assert rates.zones_below[0, 0].tolist() == pytest.approx(np.cumsum(league.zones).tolist())
    assert rates.make_fouled.shape == (2, 12, 2) and rates.rebounds_below.shape == (6, 6)
    assert rates.lengths_below[-1] == pytest.approx(1.0) and rates.scale == length_scale(league)
    with pytest.raises(SimulatorError, match="4 places were given"):
        at_league_rates(league, 4)


def test_rates_written_to_a_file_are_read_back_as_they_were() -> None:
    rates = stand_in()
    again = LeagueRates.read(rates.written())
    assert again == rates and again.source == rates.source
    assert again.written() == rates.written() and isinstance(again.zones, tuple)
    with pytest.raises(SimulatorError, match="doesn't hold the league's rates"):
        LeagueRates.read("half a file")
    with pytest.raises(SimulatorError, match="doesn't hold the league's rates"):
        LeagueRates.read('{"zones": [0.5]}')
    # A file kept before a rate was counted is counted again, not read without it.
    older = json.loads(rates.written())
    del older["early_lengths"]
    with pytest.raises(SimulatorError, match="it has no early_lengths"):
        LeagueRates.read(json.dumps(older))
