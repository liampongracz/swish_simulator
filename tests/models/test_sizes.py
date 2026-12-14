"""What the two fives' combined rebounding and their heights add to the log odds that a rebounded
miss goes to the offense."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.features.sizes import HEIGHT, size_effect_of, usual_strength_of
from swish.models import laid_out, shares
from swish.models.errors import ModelError
from swish.models.shares import OFFENSIVE
from swish.models.sizes import laid_strengths, more_offensive, sizes_of, strengths, taller
from tests.features.helpers import LAKERS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_laid_out import ORDER, made_up_models, some_chances

SLOPES = {"offense": -0.4, "defense": 0.3, "height": 0.05}


def tall(player_id: int, inches: float) -> Value:
    return make_value("F5", HEIGHT, LAKERS, player_id, inches)


def context(*held: Value, weight: float = 0.5, league: float | None = 78.0) -> Context:
    values = (
        make_value("F5", "lineup_weight", number=weight),
        make_value("F5", usual_strength_of("offense"), number=0.3),
        make_value("F5", usual_strength_of("defense"), number=0.7),
        make_value("F5", "league_height", number=league),
        *(make_value("F5", size_effect_of(name), number=slope) for name, slope in SLOPES.items()),
        *held,
    )
    return context_of(GAME, eastern(GAME.game_date, 17), values, stage=2)


def test_the_slopes_are_read_with_the_weight_in_and_a_missing_height_is_the_leagues() -> None:
    given = sizes_of(context(tall(1, 82.0), tall(2, 75.0)), [1, 2, 3])
    assert given.player_ids == (1, 2, 3)
    assert given.heights == pytest.approx([82.0, 75.0, 78.0])
    assert (given.usual_offense, given.usual_defense) == (0.3, 0.7)
    assert (given.offense, given.defense, given.height) == pytest.approx((-0.2, 0.15, 0.025))


def test_each_slope_moves_the_log_odds_by_how_far_the_fives_are_from_the_usual() -> None:
    given = sizes_of(context(), [1])
    # Two usual fives of the same height move nothing.
    assert more_offensive(given, 0.3, 0.7, 0.0) == pytest.approx([0.0])
    mine, theirs, inches = np.array([0.36, 0.3, 0.3]), np.array([0.7, 0.63, 0.7]), np.array([0.0, 0.0, 2.0])
    moved = more_offensive(given, mine, theirs, inches)
    assert moved == pytest.approx([-0.2 * np.log(1.2), 0.15 * np.log(0.9), 0.025 * 2.0])
    # Together they add up.
    assert more_offensive(given, 0.36, 0.63, 2.0) == pytest.approx([moved.sum()])
    # Nothing is moved out of all measure, and a side of no strength is moved by nothing.
    assert more_offensive(given, 0.3, 0.7, 400.0) == pytest.approx([0.5])
    assert more_offensive(given, 0.3, 0.7, -400.0) == pytest.approx([-0.5])
    assert more_offensive(given, 0.0, 0.7, 2.0) == pytest.approx([0.0])


def test_how_much_taller_the_offense_is_comes_from_the_heights_by_place() -> None:
    given = sizes_of(
        context(*(tall(player_id, 70.0 + player_id) for player_id in range(1, 11))), range(1, 12)
    )
    offense, defense = (
        np.array([[0, 1, 2, 3, 4], [5, 6, 7, 8, 10]]),
        np.array([[5, 6, 7, 8, 9], [0, 1, 2, 3, 4]]),
    )
    # The eleventh player has no height on file and is taken at the league's 78.
    assert taller(given, offense, defense) == pytest.approx([-5.0, (76 + 77 + 78 + 79 + 78) / 5 - 73.0])
    with pytest.raises(ModelError, match="five places on each side"):
        taller(given, offense[:, :4], defense)


def test_a_context_that_cannot_size_a_five_moves_nothing() -> None:
    without = sizes_of(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2), [1, 2])
    assert (without.offense, without.defense, without.height) == (0.0, 0.0, 0.0)
    assert more_offensive(without, 0.5, 0.2, 6.0) == pytest.approx([0.0])
    # Before the league has rebounded a miss there is a weight and no usual strength.
    only_the_weight = (make_value("F5", "lineup_weight", number=1.0), make_value("F5", "league_height"))
    before = sizes_of(context_of(GAME, eastern(GAME.game_date, 17), only_the_weight, stage=2), [1])
    assert more_offensive(before, 0.5, 0.2, 6.0) == pytest.approx([0.0])
    # Without the league's height a missing one can't be filled, so height alone is left out.
    unfilled = sizes_of(context(league=None), [1])
    assert unfilled.height == 0.0 and unfilled.offense == pytest.approx(-0.2)
    # With none of the slopes used nothing is moved.
    assert more_offensive(sizes_of(context(weight=0.0), [1]), 0.5, 0.2, 6.0) == pytest.approx([0.0])


def test_the_combined_strengths_are_the_ones_the_rebound_draws_use() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, _, _ = some_chances()
    mine, theirs = laid_strengths(laid, offense, defense)
    theirs_six = [0, 1, 2, 3, 4, 10]
    alone = laid_out.rebound(laid, offense, defense)[:, theirs_six].sum(axis=1)
    assert mine / (mine + theirs) == pytest.approx(alone)
    # For one miss the same, by the players' ids.
    five, against_five = [ORDER[place] for place in offense[0]], [ORDER[place] for place in defense[0]]
    one = strengths(given, five, against_five)
    assert one == pytest.approx((mine[0], theirs[0]))
    chances = shares.rebound(given, five, against_five)
    assert one[0] / sum(one) == pytest.approx(
        sum(chance for (side, _), chance in chances.items() if side == OFFENSIVE)
    )
    # What the sizes add goes to the draw as its last argument, and moves the offense's six by it.
    sized = sizes_of(
        context(*(tall(player_id, 72.0 + player_id % 9) for player_id in ORDER), weight=1.0), ORDER
    )
    more = more_offensive(sized, mine, theirs, taller(sized, offense, defense))
    assert np.abs(more).max() > 0.01
    moved = laid_out.rebound(laid, offense, defense, more)[:, theirs_six].sum(axis=1)
    assert np.log(moved / (1 - moved)) == pytest.approx(np.log(alone / (1 - alone)) + more)


def test_a_players_rebounding_on_the_night_moves_his_share_of_the_rebound() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, _, _ = some_chances()
    usual = laid_out.rebound(laid, offense, defense)
    # No lean is the same as none given.
    assert laid_out.rebound(laid, offense, defense, leans=np.zeros((len(offense), 10))) == pytest.approx(
        usual
    )
    # The first man on offense pulls twice as hard: his strength doubles against the other eleven.
    leans = np.zeros((len(offense), 10))
    leans[:, 0] = np.log(2.0)
    leaned = laid_out.rebound(laid, offense, defense, leans=leans)
    assert leaned.sum(axis=1) == pytest.approx(1.0)
    assert leaned[:, 0] / leaned[:, 1] == pytest.approx(2 * usual[:, 0] / usual[:, 1])
    assert leaned[:, 6] / leaned[:, 11] == pytest.approx(usual[:, 6] / usual[:, 11])
