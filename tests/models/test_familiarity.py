"""How long the five on offense have played together, and what that adds to a chance."""

from itertools import combinations

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.familiarity import Familiarity, five_effect_on, of_five, of_pairs, pairs_effect_on
from swish.features.lineups import OUTCOMES
from swish.features.tables import Given
from swish.models.familiarity import Familiar, apart, familiar_of, shifts, together
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import context as context_with

HOME, AWAY = (11, 12, 13, 14, 15, 16), (1, 2, 3, 4, 5, 6)
PLAYERS = (*HOME, *AWAY)
# Denver's first five has played 100 possessions together and the Lakers' 30, and their pairs those.
FIVES: dict[tuple[int, ...], int] = {(NUGGETS, *HOME[:5]): 100, (LAKERS, *AWAY[:5]): 30}
PAIRS = {
    (team, one, other): possessions
    for (team, *five), possessions in FIVES.items()
    for one, other in combinations(five, 2)
}
BY_FIVE = dict(zip(OUTCOMES, (0.01, 0.02, 0.03, 0.04, -0.05), strict=True))
BY_PAIRS = dict(zip(OUTCOMES, (0.1, 0.2, 0.3, 0.4, -0.5), strict=True))


def context(*, slopes: bool = True, table: bool = True) -> Context:
    held: list[Value | Given] = [
        Value("F7", "usual_five", team_id=NUGGETS, player_id=11, number=2.0),
        Value("F7", "usual_pairs", team_id=NUGGETS, player_id=11, number=3.0),
        Value("F7", "usual_five", team_id=LAKERS, player_id=1),
        Value("F7", "usual_pairs", team_id=LAKERS, player_id=1),
    ]
    if slopes:
        held += [Value("F7", five_effect_on(one), number=number) for one, number in BY_FIVE.items()]
        held += [Value("F7", pairs_effect_on(one), number=number) for one, number in BY_PAIRS.items()]
    if table:
        held.append(Given("F7", Familiarity(FIVES, PAIRS)))
    return context_with(*held)


def given(**asked: bool) -> Familiar:
    found = familiar_of(context(**asked), PLAYERS)
    assert found is not None
    return found


def five(*players: int) -> np.ndarray:
    return np.array([PLAYERS.index(one) for one in players])


def test_a_five_is_found_whatever_order_it_is_in() -> None:
    fives = np.array([five(*HOME[:5]), five(15, 11, 14, 12, 13), five(*AWAY[:5]), five(*HOME[1:])])
    assert together(given(), fives).tolist() == [100.0, 100.0, 30.0, 0.0]
    # Before anybody has played together there is no table, and no five has any.
    assert together(given(table=False), fives).tolist() == [0.0] * 4


def test_a_five_is_set_against_what_its_player_usually_has() -> None:
    # The first five, and the one with its last player out for one who has played with none of them.
    fives = np.array([five(*HOME[:5]), five(11, 12, 13, 14, 16), five(*AWAY[:5])])
    shooter = np.array([PLAYERS.index(11), PLAYERS.index(11), PLAYERS.index(1)])
    of_the_five, of_the_pairs = apart(given(), shooter, fives)
    # The Lakers' player has no usual, so nothing is known of how far he is from it.
    assert of_the_five == pytest.approx([of_five(100) - 2, of_five(0) - 2, 0.0])
    assert of_the_pairs == pytest.approx([of_pairs([100] * 10) - 3, of_pairs([100] * 6 + [0] * 4) - 3, 0.0])
    moved = shifts(given(), shooter, fives)
    assert moved.shape == (3, len(OUTCOMES))
    for place, outcome in enumerate(OUTCOMES):
        assert moved[:, place] == pytest.approx(
            BY_FIVE[outcome] * of_the_five + BY_PAIRS[outcome] * of_the_pairs
        )
    assert not moved[2].any()


def test_a_context_with_no_slope_gives_nothing() -> None:
    assert familiar_of(context(slopes=False), PLAYERS) is None
    # A five with a player who isn't among those asked for isn't found, and a place nobody has is nobody's.
    some = familiar_of(context(), (*HOME[:4], 0, *AWAY[:5]))
    assert some is not None and len(some.codes) == 1 and not some.pairs[4].any()
