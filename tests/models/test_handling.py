"""Who takes over the ball in a five that has less of it than usual."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.models import laid_out
from swish.models.errors import ModelError
from swish.models.handling import handling_of, leans, short_of_touches
from tests.features.helpers import LAKERS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_laid_out import ORDER, made_up_models, some_chances

# Six Lakers' touches for each minute, where the league's are 2, and the sum each usually plays
# in. The sixth has no usual sum.
TOUCHES = {11: 3.0, 12: 2.0, 13: 1.5, 14: 1.5, 15: 4.0, 16: 1.0}
USUAL = {11: 5.5, 12: 6.0, 13: 6.0, 14: 6.0, 15: 6.0}
LEAGUE, SLOPE = 2.0, 0.8


def context(*held: Value, weight: float | None = 0.5) -> Context:
    values = (
        make_value("C11", "league_touches", number=LEAGUE),
        make_value("C11", "handling_effect", number=SLOPE),
        *(() if weight is None else (make_value("C11", "lineup_weight", number=weight),)),
        *(make_value("C11", "touches", LAKERS, player, touches) for player, touches in TOUCHES.items()),
        *(make_value("C11", "usual_touches", LAKERS, player, usual) for player, usual in USUAL.items()),
        make_value("C11", "usual_touches", LAKERS, 16, None),
        *held,
    )
    return context_of(GAME, eastern(GAME.game_date, 17), values, stage=2)


def test_a_five_short_of_its_usual_touches_leans_toward_its_ball_handlers() -> None:
    given = handling_of(context(), [11, 12, 13, 14, 15, 16, 99])
    assert given.player_ids == (11, 12, 13, 14, 15, 16, 99)
    # Each player's touches over the league's, and the league's for one the context hasn't.
    assert given.touches == pytest.approx([1.5, 1.0, 0.75, 0.75, 2.0, 0.5, 1.0])
    assert given.usual[:5] == pytest.approx([5.5, 6.0, 6.0, 6.0, 6.0]) and np.isnan(given.usual[5:]).all()
    assert (given.effect, given.weight) == (SLOPE, 0.5)
    # The usual five sums to 6.0, and with the sixth player in the main handler's place to 4.5.
    fives = np.array([[0, 1, 2, 3, 4], [0, 1, 2, 3, 5]])
    short = short_of_touches(given, fives)
    assert short[0] == pytest.approx([-0.5, 0.0, 0.0, 0.0, 0.0])
    # The sixth player has no usual sum, so nothing says his five is short for him.
    assert short[1] == pytest.approx([1.0, 1.5, 1.5, 1.5, 0.0])
    lean = leans(given, fives)
    # Half the slope, times how far his touches are from the league's, times how short the five is.
    assert lean[0] == pytest.approx([0.5 * SLOPE * 0.5 * -0.5, 0.0, 0.0, 0.0, 0.0])
    assert lean[1] == pytest.approx(
        [0.5 * SLOPE * 0.5 * 1.0, 0.0, 0.5 * SLOPE * -0.25 * 1.5, 0.5 * SLOPE * -0.25 * 1.5, 0.0]
    )
    with pytest.raises(ModelError, match="five places for each chance"):
        leans(given, fives[:, :4])


def test_no_lean_is_out_of_all_measure_and_a_context_without_it_leans_nothing() -> None:
    far = handling_of(
        context(
            make_value("C11", "touches", LAKERS, 17, 90.0),
            make_value("C11", "usual_touches", LAKERS, 17, 90.0),
            weight=1.0,
        ),
        [17, 12, 13, 14, 16],
    )
    assert leans(far, np.array([[0, 1, 2, 3, 4]]))[0, 0] == 1.0
    without = handling_of(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2), [11, 12, 13, 14, 15])
    assert (without.effect, without.weight) == (0.0, 0.0)
    assert without.touches == pytest.approx(np.ones(5))
    assert leans(without, np.array([[0, 1, 2, 3, 4]])) == pytest.approx(np.zeros((1, 5)))
    # With none of it used nothing leans.
    unused = handling_of(context(weight=0.0), [11, 12, 13, 14, 16])
    assert leans(unused, np.array([[0, 1, 2, 3, 4]])) == pytest.approx(np.zeros((1, 5)))


def test_who_ends_a_chance_takes_the_lean_on_top_of_the_fives_strengths() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, *_ = some_chances()
    alone = laid_out.who_ends(laid, offense)
    lean = np.random.default_rng(3).normal(0.0, 0.3, offense.shape)
    moved = laid_out.who_ends(laid, offense, lean)
    # Each strength is multiplied by e to its lean, and the five still share what the team leaves.
    by_hand = laid.strength[offense] * np.exp(lean)
    by_hand = (1 - laid.team_share) * by_hand / by_hand.sum(axis=1, keepdims=True)
    assert moved[:, :-1] == pytest.approx(by_hand)
    assert moved.sum(axis=1) == pytest.approx(np.ones(len(offense)))
    assert moved[:, -1] == pytest.approx(alone[:, -1])
    # No lean, or the same lean for all five, changes nothing.
    assert laid_out.who_ends(laid, offense, np.zeros(offense.shape)) == pytest.approx(alone)
    assert laid_out.who_ends(laid, offense, np.full(offense.shape, 0.4)) == pytest.approx(alone)
