"""Creation (F3), fitted on makes and turnovers planted beside different passers."""

import math
from datetime import date

import numpy as np
import pytest

from swish.common import Paths
from swish.features import Context, fits
from swish.features.lineups import ASSISTED, CREATED, TURNOVER, creation_effect_on, load_effect_on
from tests.features.helpers import LAKERS, NUGGETS, add_chance
from tests.features.test_lineups import SITS, K, TwoFives
from tests.features.test_lineups import build as build_with
from tests.features.test_lineups import paths as paths
from tests.features.test_offense import AUSTIN, CORNER, LEBRON, NEW, NIKOLA, PAINT, RIM, of

__all__ = ["paths"]


def build(paths: Paths) -> Context:
    # With the load's slopes pulled to nothing, creation is fitted on the players' own rates alone.
    return build_with(paths, F1={"k": 1e15})


class Passed(TwoFives):
    """A game of two fives whose makes can be assisted."""

    def makes(self, stint: int, player_id: int, zone: str, many: int, assist: int | None = None) -> None:
        for _ in range(many):
            self.seq += 1
            add_chance(
                self.paths, self.game_id, self.seq, LAKERS, NUGGETS, player_id, "made_fg",
                stint=stint, zone=zone, assist=assist,
            )  # fmt: skip


def this_season(paths: Paths) -> Passed:
    """One game of January. Beside the usual five, whose fifth player is its passer, LeBron makes
    four at the rim, three of them from his passes, and loses the ball once. That player makes two
    in the paint, one from LeBron's pass, and Austin misses a shot. Beside the new player, who
    makes one from the corner on his own, LeBron makes four at the rim, one from Austin's pass,
    and loses the ball three times."""
    game = Passed(paths, "0022500540", date(2026, 1, 8))
    game.makes(1, LEBRON, RIM, 3, assist=SITS)
    game.makes(1, LEBRON, RIM, 1)
    game.add(1, LEBRON, "turnover", 1, turnover_type="dead")
    game.makes(1, SITS, PAINT, 1, assist=LEBRON)
    game.makes(1, SITS, PAINT, 1)
    game.add(1, AUSTIN, "missed_fg", 1, zone=CORNER)
    game.makes(2, LEBRON, RIM, 1, assist=AUSTIN)
    game.makes(2, LEBRON, RIM, 3)
    game.add(2, LEBRON, "turnover", 3, turnover_type="dead")
    game.makes(2, NEW, CORNER, 1)
    return game


# The league's players assisted 5 of their teammates' makes: 6 makes with four teammates on the
# floor for each, and then 5. Each player's own is pulled toward that by 60 makes.
LEAGUE = 5 / (4 * 6 + 4 * 5)
PASSING = {
    LEBRON: (1 + 60 * LEAGUE) / (2 + 1 + 60),
    AUSTIN: (1 + 60 * LEAGUE) / (6 + 5 + 60),
    SITS: (3 + 60 * LEAGUE) / (4 + 60),
    NEW: 60 * LEAGUE / (4 + 60),
}
# The passing around LeBron in each stint: Austin's, the two Lakers who ended no chance at the
# league's, and the fifth player's.
AROUND = (PASSING[AUSTIN] + 2 * LEAGUE + PASSING[SITS], PASSING[AUSTIN] + 2 * LEAGUE + PASSING[NEW])
# He ended five chances in the first and seven in the second.
USUAL = (5 * AROUND[0] + 7 * AROUND[1]) / 12
APART = np.array([AROUND[0] - USUAL, AROUND[1] - USUAL])


def test_creation_is_the_share_of_his_teammates_makes_a_player_assisted(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    assert context.number("F3", "league_creation") == pytest.approx(LEAGUE, abs=1e-6)
    for player in (LEBRON, AUSTIN, NEW):
        assert of(context, "F3", "creation", player) == pytest.approx(PASSING[player], abs=1e-6)
    assert of(context, "F3", "usual_creation", LEBRON) == pytest.approx(USUAL, abs=1e-6)
    # A player with no chance this season has the league's, and no usual.
    assert of(context, "F3", "creation", NIKOLA) == pytest.approx(LEAGUE, abs=1e-6)
    assert of(context, "F3", "usual_creation", NIKOLA) is None
    assert context.number("F3", "lineup_weight") == 1.0
    assert len(context.of("F3")) == 2 + len(CREATED) + 2 * 4


def test_creations_slopes_are_fitted_on_top_of_a_players_own_rates(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    assert context.number("F1", load_effect_on(TURNOVER)) == pytest.approx(0.0, abs=1e-6)
    # Of LeBron's makes at the rim 4 of 8 were assisted, which is his own rate and the league's:
    # 3 of 4 with more passing around him than usual and 1 of 4 with less. The other three makes
    # were by players in one five only, who say nothing of the slope and count among the tries
    # it is pulled toward nothing over.
    apart = np.array([*APART, 0.0])
    assisted = fits.slope(apart, np.array([3.0, 1.0, 1.0]), np.array([4.0, 4.0, 3.0]), np.zeros(3), K)
    assert assisted > 0
    assert context.number("F3", creation_effect_on(ASSISTED)) == pytest.approx(assisted, abs=1e-5)
    # He lost the ball on 4 of the 12 chances he ended, where the league lost 4 of 16: once in 5
    # with more passing around him and 3 times in 7 with less.
    own = (4 + 10 * 0.25) / (12 + 10)
    lost = fits.slope(
        apart, np.array([1.0, 3.0, 0.0]), np.array([5.0, 7.0, 4.0]), np.full(3, math.log(own / (1 - own))), K
    )
    assert lost < 0
    assert context.number("F3", creation_effect_on(TURNOVER)) == pytest.approx(lost, abs=1e-5)
    samples = {value.name: value.sample for value in context.of("F3")}
    # Eleven makes and sixteen chances ended.
    assert samples[creation_effect_on(ASSISTED)] == 11 and samples[creation_effect_on(TURNOVER)] == 16


def test_every_slope_is_missing_before_the_league_has_a_chance(paths: Paths) -> None:
    context = build(paths)
    assert {value.name: value.number for value in context.of("F3")} == {
        "lineup_weight": 1.0,
        "league_creation": None,
        **{creation_effect_on(outcome): None for outcome in CREATED},
    }
