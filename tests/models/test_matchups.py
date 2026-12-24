"""Who guards the player with the ball, what that puts on his chance, and how much bigger he is."""

from collections.abc import Callable
from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.lineups import OUTCOMES
from swish.features.matchups import Assignments
from swish.features.tables import Given
from swish.models import laid_out
from swish.models.laid_out import Guarding
from swish.models.matchups import (
    EXPECTED,
    IN_THE_BOX,
    Leans,
    Matchups,
    edges,
    guarding,
    matchups_of,
    on_him,
    size_shifts,
    times,
)
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import context as context_with
from tests.models.test_laid_out import ORDER, made_up_models, some_chances

ROLES = ("guard", "wing", "big")
# Two guards and a big of the Lakers with the ball, against two guards and a big of Denver's. The last
# guard of Denver's has guarded nobody, so the table has no chance for him.
GUARD, SECOND, BIG = 1, 2, 3
THEIR_GUARD, THEIR_BIG, UNSEEN = 11, 12, 13
PLAYERS = (GUARD, SECOND, BIG, THEIR_GUARD, THEIR_BIG, UNSEEN)
SCORES: dict[int, tuple[float, ...]] = {
    GUARD: (1.0, 0.0, 0.0), SECOND: (1.0, 0.0, 0.0), BIG: (0.0, 0.0, 1.0),
    THEIR_GUARD: (1.0, 0.0, 0.0), THEIR_BIG: (0.0, 0.0, 1.0), UNSEEN: (1.0, 0.0, 0.0),
}  # fmt: skip
SHARES: dict[int, tuple[float, ...]] = {
    THEIR_GUARD: (0.6, 0.3, 0.1), THEIR_BIG: (0.1, 0.3, 0.6), UNSEEN: (0.6, 0.3, 0.1),
    GUARD: (0.6, 0.3, 0.1), SECOND: (0.6, 0.3, 0.1), BIG: (0.1, 0.3, 0.6),
}  # fmt: skip
# Their guard guards 40 possessions a game and their big 20.
A_GAME = {THEIR_GUARD: 40.0, THEIR_BIG: 20.0}
HEIGHTS = {GUARD: 75.0, SECOND: 76.0, BIG: 84.0, THEIR_GUARD: 74.0, THEIR_BIG: 85.0}


def chances(attacker: int) -> tuple[tuple[int, float], ...]:
    """What D8's table has for a player, from the shares and the possessions a game alone."""
    expected = {one: played * float(np.dot(SCORES[attacker], SHARES[one])) for one, played in A_GAME.items()}
    return tuple((one, number / sum(expected.values())) for one, number in expected.items())


def context(*, table: bool = True) -> Context:
    team = {one: LAKERS if one < 10 else NUGGETS for one in PLAYERS}
    values: list[Value | Given] = [
        *(
            Value("P3", role, team_id=team[one], player_id=one, number=score)
            for one, scores in SCORES.items()
            for role, score in zip(ROLES, scores, strict=True)
        ),
        *(
            Value("D8", "guarded_per_game", team_id=team[one], player_id=one, number=A_GAME.get(one))
            for one in PLAYERS
        ),
        *(
            Value("P2", "height_in", team_id=team[one], player_id=one, number=tall)
            for one, tall in HEIGHTS.items()
        ),
        Value("D8", "fouler_lean", number=0.5),
        Value("D8", "rim_lean", number=0.25),
        Value("F6", EXPECTED, team_id=LAKERS, player_id=GUARD, number=-1.0),
        Value("F6", EXPECTED, team_id=LAKERS, player_id=BIG, number=2.0),
        Value("F6", IN_THE_BOX, team_id=LAKERS, player_id=GUARD, number=0.5),
        Value("F6", "three_per_inch", number=-0.02),
        Value("F6", "rim_make_per_inch", number=0.04),
        Value("F6", "other_make_per_inch", number=0.01),
    ]
    guarded_by = {one: chances(one) for one in (GUARD, SECOND, BIG)}
    league = ((0.5, 0.3, 0.2), (0.3, 0.4, 0.3), (0.2, 0.3, 0.5))
    who = Given("D8", Assignments(ROLES, league, SHARES, guarded_by))
    return context_with(*values, who) if table else context_with(*values)


def given() -> Matchups:
    found = matchups_of(context(), PLAYERS)
    assert found is not None
    return found


def places(*players: int) -> np.ndarray:
    return np.array([PLAYERS.index(one) for one in players])


def test_the_chance_on_the_floor_is_by_the_shares_and_not_by_who_plays_more() -> None:
    against = np.tile(places(THEIR_GUARD, THEIR_BIG), (2, 1))
    on = on_him(given(), places(GUARD, BIG), against)
    # Over a game their guard is on the guard for 0.6 x 40 possessions to the big's 0.1 x 20. With both
    # on the floor it is 0.6 to 0.1.
    assert on[0] == pytest.approx([6 / 7, 1 / 7]) and on[1] == pytest.approx([1 / 7, 6 / 7])
    assert dict(chances(GUARD))[THEIR_GUARD] == pytest.approx(24 / 26)


def test_a_defender_who_has_guarded_nobody_is_on_him_by_his_roles() -> None:
    against = places(THEIR_GUARD, THEIR_BIG, UNSEEN)[None, :]
    [on] = on_him(given(), places(GUARD), against)
    assert on == pytest.approx(np.array([6, 1, 6]) / 13)
    # And two who have met more than the table's roles say keep what it says.
    assert on.sum() == pytest.approx(1.0)


def test_nobody_known_is_anybody_alike_and_no_table_is_nothing() -> None:
    strangers = np.array([[0, 1]])
    # Two players of his own team weigh nothing against each other, so each is as likely.
    assert on_him(given(), places(GUARD), strangers)[0].tolist() == [0.5, 0.5]
    assert matchups_of(context(table=False), PLAYERS) is None
    # A place nobody has is nobody's.
    empty = matchups_of(context(), (GUARD, 0, THEIR_GUARD))
    assert empty is not None and not empty.weight[1].any() and not empty.weight[:, 1].any()


def test_a_five_counts_five_times_between_them_however_it_leans() -> None:
    on = np.array([[0.6, 0.1, 0.1, 0.1, 0.1], [0.2, 0.2, 0.2, 0.2, 0.2]])
    assert times(on, 0.0) is None
    for lean in (0.25, 0.5, 1.0):
        counted = times(on, lean)
        assert counted is not None and counted.sum(axis=1) == pytest.approx([5.0, 5.0])
        # With each as likely as another every one counts once, as in the sum.
        assert counted[1] == pytest.approx(np.ones(5))
        assert counted[0, 0] == pytest.approx(1 + lean * 2)
    leaning = guarding(on, Leans(steals=1.0, threes=0.5))
    assert leaning.fouls is None and leaning.rim is None and leaning.rim_makes is None
    assert leaning.steals is not None and leaning.steals[0, 0] == pytest.approx(3.0)
    assert leaning.threes is not None and leaning.threes[0, 0] == pytest.approx(2.0)


def test_the_context_says_which_draws_lean() -> None:
    assert given().leans == Leans(fouler=0.5, rim=0.25)
    counted = guarding(np.full((1, 5), 0.2), given().leans)
    assert counted.fouler is not None and counted.rim is not None
    # How many fouls there are, and the rest of what the five do, stays the sum of the five.
    assert (counted.steals, counted.fouls, counted.threes, counted.rim_makes) == (None,) * 4


def test_an_edge_is_set_against_the_one_he_usually_has() -> None:
    shooter = places(GUARD, BIG, SECOND)
    against = np.tile(places(THEIR_GUARD, THEIR_BIG), (3, 1))
    found = edges(given(), shooter, against)
    # The guard is 75 inches against 6/7 of a 74 and 1/7 of an 85, and usually an inch shorter.
    assert found[0] == pytest.approx(75 - (6 * 74 + 85) / 7 + 1)
    assert found[1] == pytest.approx(84 - (74 + 6 * 85) / 7 - 2)
    # The second guard has no usual edge.
    assert np.isnan(found[2])
    # The box score has another usual edge for the guard, and none for the big.
    in_the_box = matchups_of(context(), PLAYERS, IN_THE_BOX)
    assert in_the_box is not None
    other = edges(in_the_box, shooter, against)
    assert other[0] == pytest.approx(found[0] - 1.5) and np.isnan(other[1])
    moved = size_shifts(given(), shooter, against)
    assert moved.shape == (3, len(OUTCOMES))
    # A two at the rim has no slope, and neither has the turnover.
    assert moved[0] == pytest.approx(found[0] * np.array([-0.02, 0.0, 0.04, 0.01, 0.0]))
    assert moved[2].tolist() == [0.0] * 5


def test_a_defender_with_no_height_is_left_out_of_the_edge() -> None:
    against = places(THEIR_GUARD, UNSEEN)[None, :]
    assert edges(given(), places(GUARD), against)[0] == pytest.approx(75 - 74 + 1)
    assert np.isnan(edges(given(), places(GUARD), places(UNSEEN)[None, :])[0])


def test_each_counted_once_is_the_sum_of_the_five_in_every_draw() -> None:
    rates, shares, defended = made_up_models()
    laid = laid_out.of(rates, shares, defended, ORDER)
    offense, defenders, _, running = some_chances()
    shooter = offense[:, 0]
    ones = Guarding(*[np.ones(defenders.shape)] * 5)
    every: tuple[Callable[..., np.ndarray], ...] = (
        lambda **more: laid_out.turnover(laid, shooter, defenders, **more),
        lambda **more: laid_out.stealer(laid, defenders, **more),
        lambda **more: laid_out.fouler(laid, defenders, **more),
        lambda **more: laid_out.zones(laid, shooter, defenders, running, **more),
        lambda **more: laid_out.fouled(laid, shooter, defenders, **more),
        lambda **more: laid_out.tries(laid, shooter, defenders, running, **more),
        lambda **more: laid_out.makes(laid, shooter, defenders, **more),
    )
    for draw in every:
        assert draw(guarding=ones) == pytest.approx(draw())
        assert np.array_equal(draw(guarding=Guarding()), draw())


def test_all_on_one_defender_is_a_five_of_him() -> None:
    rates, shares, defended = made_up_models()
    # Each rim protector counts in full, or five of one man would come to less than five times him.
    laid = replace(laid_out.of(rates, shares, defended, ORDER), rim_rest=1.0, rim_make_rest=1.0)
    offense, defenders, _, running = some_chances()
    shooter = offense[:, 0]
    only = np.zeros(defenders.shape)
    only[:, 2] = 5.0
    his = np.repeat(defenders[:, 2:3], 5, axis=1)
    on_one = Guarding(only, only, only, only, only, only)
    assert laid_out.turnover(laid, shooter, defenders, guarding=on_one) == pytest.approx(
        laid_out.turnover(laid, shooter, his)
    )
    assert laid_out.fouled(laid, shooter, defenders, guarding=on_one) == pytest.approx(
        laid_out.fouled(laid, shooter, his)
    )
    assert laid_out.zones(laid, shooter, defenders, running, guarding=on_one) == pytest.approx(
        laid_out.zones(laid, shooter, his, running)
    )
    assert laid_out.makes(laid, shooter, defenders, guarding=on_one) == pytest.approx(
        laid_out.makes(laid, shooter, his)
    )
    # And he is the one credited.
    assert laid_out.stealer(laid, defenders, on_one)[:, 2] == pytest.approx(np.ones(len(shooter)))
    assert laid_out.fouler(laid, defenders, on_one)[:, 2] == pytest.approx(np.ones(len(shooter)))
