"""Who guards whom (D8) in the loop, on a made-up game of two eights, each guarded by the other's man in his
place."""

import numpy as np
import pytest

from swish.features import Value
from swish.simulator import loop, seeds, stage2
from swish.simulator.checks import all_passed, check
from swish.simulator.rates import at_league_rates
from swish.simulator.record import FAMILIARITY, MATCHUPS, MISMATCH, STAGE3_LAYERS, RunSettings
from swish.simulator.rotation import AWAY, HOME, ON_THE_FLOOR, Plan
from swish.simulator.run import simulate
from swish.simulator.stage3 import Stage3, of_the_league, stage3_of
from tests.features.helpers import LAKERS, NUGGETS
from tests.simulator.helpers import (
    CONFIG,
    LAKERS_EIGHT,
    MATCHUP_VALUES,
    NUGGETS_EIGHT,
    SEED,
    STAGE_3_VALUES,
    by_start,
    stage_2_context,
)
from tests.simulator.test_stage2 import SMALL

GAMES = 60_000


def chances(off: tuple[str, ...] = ()) -> tuple[loop._Chance, np.ndarray]:
    """A chance of Denver's in each of many games with this layer alone, less those ``off`` names, and each
    team's first five in the order of their IDs on the floor, with the places of the players on the floor who
    ended them."""
    others = [layer for layer in STAGE3_LAYERS if layer != MATCHUPS]
    given = stage2.prepare(stage_2_context(*MATCHUP_VALUES), CONFIG, by_start(), stage=3, off=(*others, *off))
    assert given.players is not None
    roster = given.roster
    five = np.zeros((1, 2, ON_THE_FLOOR), dtype=int)
    for side, eight in ((HOME, NUGGETS_EIGHT), (AWAY, LAKERS_EIGHT)):
        five[0, side] = [roster.player_ids[side].tolist().index(one) for one in eight[:ON_THE_FLOOR]]
    plan = Plan(np.tile(five, (96, 1, 1)))
    tip, floor, stage3 = (seeds.stream(SEED, 0, name) for name in (seeds.TIP, seeds.FLOOR, seeds.STAGE3))
    block = loop._Block(
        at_league_rates(by_start(), roster.places), roster, plan, GAMES, tip, floor, 0, True, given.players,
        stage3=stage3, later=given.later,
    )  # fmt: skip
    every = np.arange(GAMES)
    block.start_period(every, np.zeros(GAMES, dtype=int))
    block.lineup[:] = five
    drawn = floor.random((GAMES, block.width))
    found = block._of_the_players(given.players, every, np.full(GAMES, HOME), drawn)
    return found, (found.attackers == found.who[:, None]).argmax(axis=1)


def test_a_shooting_foul_is_charged_more_often_to_the_man_on_him() -> None:
    chance, seat = chances()
    fouls = chance.whistled & chance.whistled_on.any(axis=1)
    mine = chance.whistled_on[np.arange(GAMES), seat][fouls]
    # Of the five on the floor the one across from him is on him for 0.65 in 0.85, and every defender
    # fouls as often: at a lean of 0.8 he has 0.2 of a fifth and 0.8 of that.
    assert mine == pytest.approx(0.2 * 0.2 + 0.8 * 0.65 / 0.85)
    assert chance.whistled_on.sum(axis=1) == pytest.approx(1.0)


def test_nothing_else_of_a_chance_leans_to_him() -> None:
    chance, seat = chances()
    without, same = chances(off=(MATCHUPS,))
    assert without.whistled_on == pytest.approx(0.2) and np.array_equal(seat, same)
    for name in ("turned", "stealer", "zone", "fouled", "made", "assister", "blocker", "rebounder"):
        assert np.array_equal(getattr(without, name), getattr(chance, name)), name


def test_the_league_and_a_game_with_nobody_named_have_nobody_guarding() -> None:
    context = stage_2_context(*STAGE_3_VALUES)
    ids = (*NUGGETS_EIGHT, *LAKERS_EIGHT)
    assert of_the_league(context, by_start()).guards is None
    assert stage3_of(context, (NUGGETS, LAKERS), by_start()).guards is None
    assert stage3_of(context, (NUGGETS, LAKERS), by_start(), (), ids).guards is not None
    # A context whose lean is nothing has no more to say than stage 2.
    even = [value for value in MATCHUP_VALUES if not (isinstance(value, Value) and "lean" in value.name)]
    assert not stage3_of(stage_2_context(*even), (NUGGETS, LAKERS), by_start(), (), ids).draws
    assert not Stage3().draws


@pytest.mark.parametrize("off", [(), (MATCHUPS,)])
def test_a_run_with_who_guards_whom_passes_every_check(off: tuple[str, ...]) -> None:
    run = simulate(
        stage_2_context(*STAGE_3_VALUES), RunSettings(stage=3, layers_off=off), SMALL, league=by_start()
    )
    assert all_passed(check(run.simulations))


@pytest.mark.parametrize("name", [MISMATCH, FAMILIARITY])
def test_the_layers_of_what_was_dropped_move_nothing(name: str) -> None:
    ids = (*NUGGETS_EIGHT, *LAKERS_EIGHT)
    context = stage_2_context(*MATCHUP_VALUES)
    others = [layer for layer in STAGE3_LAYERS if layer != name]
    assert not stage3_of(context, (NUGGETS, LAKERS), by_start(), others, ids).draws
