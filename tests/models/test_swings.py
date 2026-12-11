"""The player's night: the swings a context has, and what a night does to the laid-out rates."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, Value
from swish.models.errors import ModelError
from swish.models.laid_out import of as laid_out_of
from swish.models.swings import nights, of_the_league, on_the_night, swings_of
from tests.features.helpers import LAKERS
from tests.models.test_baseline import context as context_with
from tests.models.test_laid_out import ORDER, made_up_models


def context(**players: tuple[float, float]) -> Context:
    """A context whose league swings are 0.2 in usage and 0.1 in accuracy, with some players'
    own: p7=(0.3, 0.05) is player 7's."""
    values = [
        Value("C13", "league_usage_swing", number=0.2),
        Value("C13", "league_accuracy_swing", number=0.1),
    ]
    for name, (usage, accuracy) in players.items():
        player_id = int(name.removeprefix("p"))
        values.append(Value("C13", "usage_swing", team_id=LAKERS, player_id=player_id, number=usage))
        values.append(Value("C13", "accuracy_swing", team_id=LAKERS, player_id=player_id, number=accuracy))
    return context_with(*values)


def test_a_player_the_context_says_nothing_of_has_the_leagues_swings() -> None:
    given = swings_of(context(p7=(0.3, 0.05)), [7, 8])
    assert given is not None
    assert given.usage.tolist() == [0.3, 0.2]
    assert given.accuracy.tolist() == [0.05, 0.1]
    assert of_the_league(given).usage.tolist() == [0.2, 0.2]
    assert of_the_league(given).accuracy.tolist() == [0.1, 0.1]


def test_no_night_is_swung_without_the_leagues_swing() -> None:
    assert swings_of(context_with(), [7]) is None


def test_a_night_multiplies_the_strength_and_shifts_the_log_odds() -> None:
    given = swings_of(context(p7=(0.3, 0.05)), [7, 8])
    assert given is not None
    times, shifts = nights(given, np.array([[1.0, -2.0], [0.0, 1.0]]))
    assert times == pytest.approx([np.exp(0.3 - 0.045), np.exp(-0.02)])
    assert shifts == pytest.approx([-0.1, 0.1])
    # Over many nights the multiplier averages 1.
    many = np.random.default_rng(5).standard_normal((200_000, 2, 2))
    times, shifts = nights(given, many)
    assert times.shape == shifts.shape == (200_000, 2)
    assert times.mean(axis=0) == pytest.approx([1.0, 1.0], abs=0.005)
    assert shifts.std(axis=0) == pytest.approx([0.05, 0.1], abs=0.002)
    with pytest.raises(ModelError, match="a row for each of the 2 players"):
        nights(given, np.zeros((3, 2)))


def test_the_rates_of_a_night_move_only_the_strength_and_the_accuracy() -> None:
    laid = laid_out_of(*made_up_models(), ORDER[:3])
    tonight = on_the_night(laid, np.array([2.0, 1.0, 0.5]), np.array([0.4, 0.0, -0.4]))
    assert tonight.strength == pytest.approx(laid.strength * [2.0, 1.0, 0.5])
    odds, moved = laid.accuracy / (1 - laid.accuracy), tonight.accuracy / (1 - tonight.accuracy)
    assert moved[0] == pytest.approx(odds[0] * np.exp(0.4))
    assert moved[1] == pytest.approx(odds[1])
    assert moved[2] == pytest.approx(odds[2] * np.exp(-0.4))
    back = replace(tonight, strength=laid.strength, accuracy=laid.accuracy)
    assert all(np.array_equal(getattr(back, name), getattr(laid, name)) for name in vars(laid))
    with pytest.raises(ModelError, match="one of each for each player"):
        on_the_night(laid, np.ones(2), np.zeros(3))
