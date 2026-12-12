"""Emptying the bench: the chance at each step, the steps of many games at once, and who plays."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Value, tables
from swish.features.rotations import LEADING, STEPS, TRAILING, BenchEmptied, emptied_table
from swish.models.benching import (
    bench_five,
    bench_of,
    benching_of,
    by_step,
    chance_of_emptying,
    chances_of_emptying,
    emptied_along,
    regulars_of,
    stepped,
)
from swish.models.errors import RotationError
from swish.models.rotation import tonight
from tests.features.helpers import LAKERS
from tests.models.test_rotation import EIGHT, held

# A team 20 to 24 up empties its bench at one step in 10 with under two minutes left and at one in
# 50 with six to nine left. A team as far behind does at one in 20 with under two left.
COUNTED = {(LEADING, 1, 0): (10, 1), (LEADING, 1, 3): (50, 1), (TRAILING, 1, 0): (20, 1)}
TABLE = emptied_table(COUNTED, 0)


def test_a_step_reads_its_margin_and_its_minutes_left() -> None:
    benching = by_step(TABLE, 10.0)
    assert benching.chances.shape == (2, 4, STEPS) and benching.least_margin == 15
    # Step 93 has a minute and a half left, and step 80 has eight.
    assert chance_of_emptying(benching, 22, 93) == pytest.approx(0.1)
    assert chance_of_emptying(benching, 22, 80) == pytest.approx(0.02)
    assert chance_of_emptying(benching, -22, 93) == pytest.approx(0.05)
    # Nothing was counted 25 or more up, under 15 the bench is never emptied, nor in the first half.
    assert chance_of_emptying(benching, 27, 93) == 0.0
    assert chance_of_emptying(benching, 14, 93) == 0.0 and chance_of_emptying(benching, -14, 93) == 0.0
    assert (benching.chances[:, :, :48] == 0.0).all()
    margins = np.array([22, -22, 14, 24, 25, 0])
    assert chances_of_emptying(benching, margins, 93) == pytest.approx([0.1, 0.05, 0.0, 0.1, 0.0, 0.0])


def test_the_regulars_stay_off_until_the_margin_closes() -> None:
    benching = by_step(TABLE, 10.0)
    emptied = np.array([False, False, True, True, True])
    margins = np.array([22, 22, 12, 9, -9])
    draws = np.array([0.09, 0.11, 0.99, 0.0, 0.0])
    # The first's draw is under its chance and the second's isn't. The third's margin is under
    # the least and over the close, so it stays as it was. The last two have closed.
    assert stepped(benching, emptied, margins, 93, draws).tolist() == [True, False, True, False, False]


def test_the_chance_along_a_path_is_what_many_games_come_to() -> None:
    benching = by_step(TABLE, 10.0)
    # 22 up through the fourth quarter but for two steps at 8 up with five minutes left.
    margins = [0] * 72 + [22] * 14 + [8] * 2 + [22] * 8
    chance = emptied_along(benching, margins)
    assert chance[:79].tolist() == [0.0] * 79
    # From nine minutes left to six, the chance each step is one in 50: after six steps of them
    # 1 - 0.98 ** 6. Then nothing was counted until under two minutes.
    assert chance[84] == pytest.approx(1 - 0.98**6) and chance[85] == chance[84]
    assert chance[86] == 0.0 and chance[87] == 0.0 and chance[92] == 0.0
    assert chance[95] == pytest.approx(1 - 0.9**3)
    generator = np.random.default_rng(5)
    emptied = np.zeros(200_000, dtype=bool)
    seen = []
    for step, margin in enumerate(margins):
        emptied = stepped(benching, emptied, np.full(emptied.shape, margin), step, generator.random(200_000))
        seen.append(emptied.mean())
    assert seen == pytest.approx(chance, abs=0.004)


def test_the_bench_five_are_the_five_in_uniform_with_the_fewest_minutes() -> None:
    usual = {1: 36.0, 2: 35.0, 3: 34.0, 4: 33.0, 5: 32.0, 6: 26.0, 7: 24.0, 8: 20.0}
    game = held(minutes=usual)
    night = tonight(game, LAKERS, dict.fromkeys(EIGHT, True))
    assert regulars_of(night) == (1, 2, 3, 4, 5)
    # Three aren't regulars, so the two regulars with the fewest minutes stay on beside them.
    assert bench_of(night) == (4, 5, 6, 7, 8)
    # The places are in the caller's order of players, as a template's are.
    order = (8, 7, 6, 5, 4, 3, 2, 1, 99)
    five = bench_five(game, LAKERS, order, [player_id in usual for player_id in order])
    assert sorted(order[place] for place in five) == [4, 5, 6, 7, 8]
    with pytest.raises(RotationError, match="4 players in uniform"):
        bench_five(game, LAKERS, order, [player_id < 5 for player_id in order])


def test_a_context_gives_the_table_by_step_with_where_the_margin_closes() -> None:
    game = held(minutes=dict.fromkeys(EIGHT, 30.0))
    assert benching_of(game) is None
    given = tables.given("B9", TABLE)
    with_table = replace(game, tables=(*game.tables, given))
    assert isinstance(given.table, BenchEmptied)
    benching = benching_of(with_table)
    # Without the registry's number the regulars come back under the least margin.
    assert benching is not None and benching.margin_closes == 15.0
    said = replace(with_table, values=(*with_table.values, Value("B9", "margin_closes", number=10.0)))
    closes = benching_of(said)
    assert closes is not None and closes.margin_closes == 10.0
    assert np.array_equal(closes.chances, benching.chances)
