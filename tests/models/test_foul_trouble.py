"""Foul trouble: the chance a player is benched for a foul, when he is back, and who replaces him."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Value, tables
from swish.features.fouls import trouble_table
from swish.features.rotations import STEPS, Rotations
from swish.models.foul_trouble import (
    FOULS_OUT,
    by_step,
    chance_of_sitting,
    chances_of_sitting,
    from_foul,
    stand_ins,
    trouble_of,
)
from tests.features.helpers import LAKERS
from tests.models.test_rotation import EIGHT, held

# With six minutes or more of the first quarter left, a player sits after one first foul in ten and
# after eight second fouls in ten. In the third, after one first in ten and a fourth every time.
COUNTED = {
    (0, 0, 2): (100, 10),
    (1, 0, 2): (100, 82),
    (0, 2, 2): (100, 10),
    (3, 2, 2): (100, 100),
    (2, 2, 2): (100, 5),
}
TABLE = trouble_table(COUNTED, 0)


def test_a_fouls_chance_is_its_share_over_a_first_fouls() -> None:
    trouble = by_step(TABLE, 5.0)
    assert trouble.chances.shape == (FOULS_OUT + 1, STEPS)
    # The foul explains 72 of the 90 in a hundred who wouldn't have sat anyway.
    assert chance_of_sitting(trouble, 2, 3) == pytest.approx(0.8)
    assert chance_of_sitting(trouble, 4, 50) == pytest.approx(1.0)
    # A third foul in the third quarter sat a player less often than a first: no chance.
    assert chance_of_sitting(trouble, 3, 50) == 0.0
    # A first foul benches nobody, a sixth is the simulator's, and nothing was counted late in
    # the first quarter.
    assert chance_of_sitting(trouble, 1, 3) == 0.0 and chance_of_sitting(trouble, 6, 3) == 0.0
    assert chance_of_sitting(trouble, 0, 3) == 0.0 and chance_of_sitting(trouble, 9, 3) == 0.0
    assert chance_of_sitting(trouble, 2, 20) == 0.0
    fouls = np.array([1, 2, 4, 6])
    assert chances_of_sitting(trouble, fouls, 3) == pytest.approx([0.0, 0.8, 0.0, 0.0])


def test_from_a_later_foul_the_earlier_ones_sit_nobody() -> None:
    whole = by_step(TABLE, 5.0)
    later = from_foul(whole, 4)
    assert chance_of_sitting(later, 2, 3) == 0.0 and chance_of_sitting(later, 3, 50) == 0.0
    assert chance_of_sitting(later, 4, 50) == pytest.approx(1.0)
    assert np.array_equal(later.back, whole.back)
    assert np.array_equal(from_foul(whole, 2).chances, whole.chances)
    assert not from_foul(whole, 6).chances.any()


def test_a_benched_player_is_back_for_the_next_period_or_late_in_the_fourth() -> None:
    trouble = by_step(TABLE, 5.0)
    assert trouble.back[3] == 24 and trouble.back[23] == 24 and trouble.back[24] == 48
    assert trouble.back[71] == 72
    # In the fourth quarter he is back with five minutes left, and from then he is done.
    assert trouble.back[72] == 86 and trouble.back[85] == 86
    assert trouble.back[86] == STEPS and trouble.back[95] == STEPS


def test_a_context_gives_what_a_foul_does() -> None:
    game = held(minutes=dict.fromkeys(EIGHT, 30.0))
    assert trouble_of(game) is None
    with_table = replace(game, tables=(*game.tables, tables.given("E6", TABLE)))
    late = replace(with_table, values=(*with_table.values, Value("E6", "late_minutes", number=4.0)))
    trouble = trouble_of(late)
    assert trouble is not None and trouble.back[72] == 88
    assert chance_of_sitting(trouble, 2, 3) == pytest.approx(0.8)
    # Without the caution a player in foul trouble is charged at his own rate.
    assert (trouble.caution == 1.0).all() and trouble.caution.shape == (FOULS_OUT + 1,)
    careful = trouble_of(replace(late, values=(*late.values, Value("E6", "charged_holding_4", number=0.6))))
    assert careful is not None and careful.caution == pytest.approx([1, 1, 1, 1, 0.6, 1, 1])
    # Sitting nobody before a later foul keeps the caution.
    assert from_foul(careful, 5).caution == pytest.approx(careful.caution)


def test_a_players_stand_ins_are_who_has_come_on_for_him() -> None:
    # 6 has come on for 1 three times in four, 7 once, and nobody has for 2.
    came_on = {LAKERS: {1: {6: 3.0, 7: 1.0}}}
    library = tables.given("B13", Rotations({LAKERS: ()}, came_on, {LAKERS: {1: 4.0}}))
    game = held(minutes=dict.fromkeys(EIGHT, 30.0))
    kept = [value for value in game.values if value.name != "pair_k"]
    no_prior = Value("B13", "pair_k", number=0.0)
    game = replace(game, tables=(*game.tables, library), values=(*kept, no_prior))
    order = (8, 7, 6, 5, 4, 3, 2, 1)
    stand = stand_ins(game, LAKERS, order)
    assert stand.shape == (8, 8)
    # 1 is at place 7: 6, at place 2, is first, then 7, at place 1, then the rest in their order.
    assert stand[7].tolist() == [2, 1, 0, 3, 4, 5, 6, 7]
    # Nobody has come on for 2, at place 6: the others in their order, and himself last.
    assert stand[6].tolist() == [0, 1, 2, 3, 4, 5, 7, 6]
    assert all(sorted(row) == list(range(8)) and row[-1] == place for place, row in enumerate(stand.tolist()))
