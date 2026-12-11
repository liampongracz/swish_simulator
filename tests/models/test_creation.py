"""Creation: how far the passing around a player is from his usual, and what that adds to the log
odds of a turnover and of an assisted make."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.lineups import ASSISTED, OUTCOMES, TURNOVER, creation_effect_on
from swish.features.shares import LINEUP_WEIGHT
from swish.models import laid_out
from swish.models.errors import ModelError
from swish.models.lineups import assisted_shift, created_of, creation_apart, creation_shifts
from tests.features.helpers import LAKERS
from tests.models.test_baseline import context as context_with
from tests.models.test_laid_out import ORDER, made_up_models, some_chances

LEAGUE = 0.12
PLAYERS = (1, 2, 3, 4, 5)
SHOOTER = np.array([0, 1, 2])
FIVE = np.tile(np.arange(5), (3, 1))


def of(name: str, player_id: int, number: float) -> Value:
    return Value("F3", name, team_id=LAKERS, player_id=player_id, number=number)


def context(weight: float = 0.5) -> Context:
    """Player 1 assists 0.3 of his teammates' makes and usually has 0.4 around him, 2 assists 0.1
    with no usual, and 3 assists 0.05 and usually has 0.7 around him."""
    return context_with(
        Value("F3", LINEUP_WEIGHT, number=weight),
        Value("F3", "league_creation", number=LEAGUE),
        Value("F3", creation_effect_on(TURNOVER), number=-2.0),
        Value("F3", creation_effect_on(ASSISTED), number=4.0),
        of("creation", 1, 0.3),
        of("usual_creation", 1, 0.4),
        of("creation", 2, 0.1),
        of("creation", 3, 0.05),
        of("usual_creation", 3, 0.7),
    )


def test_the_passing_around_a_player_is_set_against_what_he_usually_has() -> None:
    given = created_of(context(), PLAYERS)
    # A teammate the context says nothing of has the league's rate.
    assert given.creation == pytest.approx([0.3, 0.1, 0.05, LEAGUE, LEAGUE])
    far = creation_apart(given, SHOOTER, FIVE)
    assert far[0] == pytest.approx(0.1 + 0.05 + 2 * LEAGUE - 0.4)
    # A player with no usual has nothing to be far from.
    assert far[1] == 0.0
    assert far[2] == pytest.approx(0.3 + 0.1 + 2 * LEAGUE - 0.7)
    # The slopes have the weight in. Only the turnover of the five draws' log odds is moved.
    assert (given.turnover, given.assisted) == (-1.0, 2.0)
    moved = creation_shifts(given, SHOOTER, FIVE)
    assert moved.shape == (3, len(OUTCOMES))
    assert moved[:, OUTCOMES.index(TURNOVER)] == pytest.approx(-1.0 * far)
    assert not np.delete(moved, OUTCOMES.index(TURNOVER), axis=1).any()
    assert assisted_shift(given, SHOOTER, FIVE) == pytest.approx(2.0 * far)
    with pytest.raises(ModelError, match="the player with the ball among them"):
        creation_apart(given, np.array([0]), np.array([[1, 2, 3, 4, 4]]))


def test_a_context_without_the_feature_moves_nothing() -> None:
    given = created_of(context_with(), PLAYERS)
    assert (given.turnover, given.assisted) == (0.0, 0.0)
    assert not creation_shifts(given, SHOOTER, FIVE).any()
    assert not assisted_shift(given, SHOOTER, FIVE).any()
    # Nor does one with the slopes and no league rate to give a teammate it hasn't.
    slopes_alone = context_with(
        Value("F3", LINEUP_WEIGHT, number=1.0), Value("F3", creation_effect_on(TURNOVER), number=-2.0)
    )
    assert created_of(slopes_alone, PLAYERS).turnover == 0.0


def test_the_assist_moves_by_what_the_passing_adds() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, _, zone, _ = some_chances()
    shooter, teammates = offense[:, 0], offense[:, 1:]
    alone = laid_out.assist(laid, shooter, teammates, zone)
    more = np.linspace(-0.5, 0.5, len(shooter))
    moved = laid_out.assist(laid, shooter, teammates, zone, more)
    assert moved.sum(axis=1) == pytest.approx(np.ones(len(shooter)))
    before, after = 1 - alone[:, -1], 1 - moved[:, -1]
    inside = (before > 0) & (before < 1)
    assert inside.any()
    assert np.log(after[inside] / (1 - after[inside])) == pytest.approx(
        np.log(before[inside] / (1 - before[inside])) + more[inside]
    )
    # Which teammate it was is as it was.
    assert moved[inside, :4] / after[inside, None] == pytest.approx(alone[inside, :4] / before[inside, None])
    assert laid_out.assist(laid, shooter, teammates, zone, np.zeros(len(shooter))) == pytest.approx(alone)
