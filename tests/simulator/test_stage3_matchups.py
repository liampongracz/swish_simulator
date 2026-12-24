"""Who guards whom (D8) and the size mismatch (F6) in the loop, on a made-up game of two eights, each
guarded by the other's man in his place."""

import numpy as np
import pytest

from swish.features import Value
from swish.features.lineups import OUTCOMES
from swish.features.shares import LINEUP_WEIGHT
from swish.features.tables import Given
from swish.models import laid_out
from swish.simulator import loop, seeds, stage2
from swish.simulator.checks import all_passed, check
from swish.simulator.players import Players, ids_of
from swish.simulator.rates import at_league_rates
from swish.simulator.record import MATCHUPS, MISMATCH, STAGE3_LAYERS, RunSettings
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

# Denver's first defender keeps shots from the rim, and nobody else does.
RIM = (
    Value("D1", LINEUP_WEIGHT, number=1.0),
    Value("D1", "rim_deterrence", team_id=NUGGETS, player_id=NUGGETS_EIGHT[0], number=-1.0),
)
GAMES = 60_000


def prepared(*more: Value | Given, off: tuple[str, ...] = ()) -> tuple[stage2.Prepared, Players]:
    """The made-up game with these two layers alone, less those ``off`` names."""
    others = [layer for layer in STAGE3_LAYERS if layer not in (MATCHUPS, MISMATCH)]
    found = stage2.prepare(
        stage_2_context(*MATCHUP_VALUES, *more), CONFIG, by_start(), stage=3, off=(*others, *off)
    )
    assert found.players is not None
    return found, found.players


def chances(offense: int, *more: Value | Given, off: tuple[str, ...] = ()) -> tuple[loop._Chance, np.ndarray]:
    """A chance of one team in each of many games, with each team's first five in the order of their IDs on
    the floor, and the places of the players on the floor who ended them."""
    given, players = prepared(*more, off=off)
    roster = given.roster
    five = np.zeros((1, 2, ON_THE_FLOOR), dtype=int)
    for side, eight in ((HOME, NUGGETS_EIGHT), (AWAY, LAKERS_EIGHT)):
        five[0, side] = [roster.player_ids[side].tolist().index(one) for one in eight[:ON_THE_FLOOR]]
    plan = Plan(np.tile(five, (96, 1, 1)))
    tip, floor, stage3 = (seeds.stream(SEED, 0, name) for name in (seeds.TIP, seeds.FLOOR, seeds.STAGE3))
    block = loop._Block(
        at_league_rates(by_start(), roster.places), roster, plan, GAMES, tip, floor, 0, True, players,
        stage3=stage3, later=given.later,
    )  # fmt: skip
    every = np.arange(GAMES)
    block.start_period(every, np.zeros(GAMES, dtype=int))
    block.lineup[:] = five
    found = block._of_the_players(players, every, np.full(GAMES, offense), floor.random((GAMES, block.width)))
    seat = (found.attackers == found.who[:, None]).argmax(axis=1)
    return found, seat


def test_a_shooting_foul_is_charged_more_often_to_the_man_on_him() -> None:
    chance, seat = chances(HOME)
    fouls = chance.whistled & chance.whistled_on.any(axis=1)
    mine = chance.whistled_on[np.arange(GAMES), seat][fouls]
    # Of the five on the floor the one across from him is on him for 0.65 in 0.85, and every defender
    # fouls as often: at a lean of 0.8 he has 0.2 of a fifth and 0.8 of that.
    assert mine == pytest.approx(0.2 * 0.2 + 0.8 * 0.65 / 0.85)
    assert chance.whistled_on.sum(axis=1) == pytest.approx(1.0)
    # How many there are goes with the five as before, and with the layer off so does who is charged.
    without, _ = chances(HOME, off=(MATCHUPS,))
    assert without.whistled_on == pytest.approx(0.2)
    assert np.array_equal(without.fouled, chance.fouled) and np.array_equal(without.made, chance.made)


def test_the_rim_is_kept_by_the_one_on_him_a_little_more_than_by_the_rest() -> None:
    share = {}
    for off in ((), (MATCHUPS,)):
        chance, seat = chances(AWAY, *RIM, off=(MISMATCH, *off))
        twos = chance.shot & (chance.zone < 3)
        share[off] = [(chance.zone[twos & (seat == one)] == 0).mean() for one in range(ON_THE_FLOOR)]
    # The five's effect is the first defender's alone. With every defender alike it is on all of them.
    assert np.ptp(share[MATCHUPS,]) < 0.04
    assert share[()][0] < share[MATCHUPS,][0] - 0.05
    assert all(share[()][one] > share[MATCHUPS,][one] for one in range(1, ON_THE_FLOOR))


def test_a_player_with_the_edge_makes_more_and_shoots_fewer_threes() -> None:
    (given, players), off = prepared(), prepared(off=(MISMATCH,))[0]
    assert given.later.sizes is not None and off.later.sizes is None and off.later.guards is not None
    sized, seat = chances(AWAY)
    plain, plain_seat = chances(AWAY, off=(MISMATCH,))
    assert np.array_equal(seat, plain_seat)
    first = (seat == 0) & sized.his
    others = (seat > 0) & sized.his
    # Six inches at 0.1 for each is 0.6 in log odds of a three, and the rest of the ten are as tall as
    # whoever is on them.
    laid, ids = players.laid, ids_of(given.roster)
    him = np.array([ids.index(LAKERS_EIGHT[0])])
    five = np.array([[ids.index(one) for one in NUGGETS_EIGHT[:ON_THE_FLOOR]]])
    beside = np.zeros((1, len(OUTCOMES)))
    beside[0, OUTCOMES.index("three")] = -0.6
    mix = laid_out.tries(laid, him, five, np.array([False]), beside)[0]
    threes = (sized.zone[first & sized.shot] >= 3).mean()
    # In transition his threes are the league's, so they don't come quite as far down.
    assert threes == pytest.approx(mix[3:].sum(), abs=0.03)
    assert threes < (plain.zone[first & plain.shot] >= 3).mean() - 0.05
    assert sized.made[first & sized.shot].mean() > plain.made[first & plain.shot].mean() + 0.03
    assert np.array_equal(sized.made[others], plain.made[others])


def test_the_league_and_a_game_with_nobody_named_have_neither() -> None:
    context = stage_2_context(*STAGE_3_VALUES)
    later = of_the_league(context, by_start())
    assert later.guards is None and later.sizes is None
    unnamed = stage3_of(context, (NUGGETS, LAKERS), by_start())
    assert unnamed.guards is None and unnamed.sizes is None
    # A context whose leans are nothing has no more to say than stage 2.
    ids = (*NUGGETS_EIGHT, *LAKERS_EIGHT)
    even = [value for value in MATCHUP_VALUES if not (isinstance(value, Value) and "lean" in value.name)]
    without = stage3_of(stage_2_context(*even), (NUGGETS, LAKERS), by_start(), (), ids)
    assert without.guards is None and without.sizes is not None
    assert without.draws and not Stage3().draws


@pytest.mark.parametrize("off", [(), (MATCHUPS,), (MISMATCH,)])
def test_a_run_with_who_guards_whom_passes_every_check(off: tuple[str, ...]) -> None:
    run = simulate(
        stage_2_context(*STAGE_3_VALUES), RunSettings(stage=3, layers_off=off), SMALL, league=by_start()
    )
    assert all_passed(check(run.simulations))
