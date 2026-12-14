"""The rotation timeline: a team's past rotations edited for tonight's players and minutes."""

import itertools
from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
import pytest

from swish.features import Context, Value, tables
from swish.features.rotations import ON_THE_FLOOR, STEPS, Rotation, Rotations, spells_of
from swish.features.tables import Given
from swish.models.errors import RotationError
from swish.models.rotation import (
    Night,
    _budget,
    _Pairs,
    edited,
    fits,
    garbage_time,
    neutral,
    on_the_floor,
    seats_of,
    templates_for,
    tonight,
    weights_of,
)
from tests.features.helpers import LAKERS
from tests.models.test_baseline import context, roster

STARTERS, BENCH = (1, 2, 3, 4, 5), (6, 7, 8)
NEW = 9
NO_PAIRS = _Pairs({}, {}, {}, 4.0)


def night(starters: Sequence[int] = STARTERS, bench: Sequence[int] = BENCH) -> list[list[int]]:
    """A game's fives. Each quarter the five start, the first two of the bench come on for the
    last two starters at six minutes, and the third for the first starter at nine."""
    first, *_, fourth, fifth = starters
    fives = []
    for _ in range(4):
        fives += [sorted(starters)] * 12
        fives += [sorted({*starters} - {fourth, fifth} | set(bench[:2]))] * 6
        fives += [sorted({*starters} - {first, fourth, fifth} | set(bench[:3]))] * 6
    return fives


def rotation(
    game_id: str = "a", starters: Sequence[int] = STARTERS, bench: Sequence[int] = BENCH
) -> Rotation:
    return Rotation(
        game_id, date(2026, 1, 10), 2025, 5, spells_of(night(starters, bench)), (*starters, *bench)
    )


def steps_in(fives: Sequence[Sequence[int]]) -> dict[int, int]:
    played: dict[int, int] = {}
    for five in fives:
        assert len(set(five)) == 5
        for player_id in five:
            played[player_id] = played.get(player_id, 0) + 1
    return played


def test_a_rotation_weighs_less_with_age_and_with_each_of_its_eight_who_is_missing() -> None:
    usual = rotation("a")
    other = rotation("b", starters=(1, 2, 3, 4, 6), bench=(5, 7, 8))
    thin = rotation("c", bench=(6, 7, NEW))
    everyone = (*STARTERS, *BENCH)
    weights = weights_of([usual, other, thin, usual], STARTERS, everyone, 2.0, 0.4, 0.7)
    # The newest counts 1, and one two games older half. One of the second's starters doesn't
    # start tonight, and one of the third's three reserves isn't in uniform.
    assert weights == pytest.approx([0.5**1.5, 0.5 * 0.4, 0.5**0.5 * 0.7, 1.0])
    # A rotation fits when each of its starters who is in uniform starts.
    assert fits(usual, STARTERS, everyone) and not fits(other, STARTERS, everyone)
    assert fits(other, STARTERS, (1, 2, 3, 4, 5, 7, 8))


def test_a_rotation_is_five_seats_and_who_takes_whose_is_by_the_pairs() -> None:
    seats = seats_of(rotation())
    assert len(seats) == 5 and all(seat[0][1] == 0 and seat[-1][2] == STEPS for seat in seats)
    for seat in seats:
        assert all(before[2] == after[1] for before, after in itertools.pairwise(seat))
    # With nothing to say who came on for whom, the two who change at six minutes pair in order.
    assert [spell[0] for spell in next(seat for seat in seats if seat[0][0] == 4)][:2] == [4, 6]
    # Where 7 has usually come on for 4, he takes 4's seat.
    paired = seats_of(rotation(), _Pairs({4: {7: 3.0}}, {4: 3.0}, {}, 1.0))
    assert [spell[0] for spell in next(seat for seat in paired if seat[0][0] == 4)][:2] == [4, 7]


def test_a_rotation_played_again_by_the_same_players_for_the_same_minutes_is_unchanged() -> None:
    played = rotation()
    assert [sorted(five) for five in edited(played, STARTERS, played.steps_of(), NO_PAIRS)] == played.fives()


def test_an_absent_starters_spells_pass_to_the_stand_in_and_the_minutes_are_fitted() -> None:
    played = rotation()
    budget = {2: 72, 3: 72, 4: 52, 5: 52, 6: 60, 7: 52, 8: 48, NEW: 72}
    fives = edited(played, (2, 3, 4, 5, NEW), budget, NO_PAIRS)
    assert sorted(fives[0]) == [2, 3, 4, 5, NEW]
    got = steps_in(fives)
    assert set(got) == set(budget)
    assert all(abs(got[player_id] - steps) <= 1 for player_id, steps in budget.items())
    # A reserve of that night who starts tonight swaps with the starter he replaces at the tip:
    # the starter of that night comes on in the reserve's spells.
    swapped = edited(played, (1, 2, 3, 4, 6), played.steps_of(), NO_PAIRS)
    assert sorted(swapped[0]) == [1, 2, 3, 4, 6] and 5 in swapped[12] and 6 not in swapped[12]
    assert steps_in(swapped) == played.steps_of()


def in_the_spells_of_the_third_reserve(fives: Sequence[Sequence[int]], player_id: int) -> int:
    """How many of the steps the third reserve played that night a player is on the floor for:
    the last three minutes of each quarter."""
    return sum(player_id in fives[step] for step in range(STEPS) if step % 24 >= 18)


def test_who_takes_an_absent_reserves_spells_is_by_the_pairs_and_then_by_position() -> None:
    played = rotation()
    # 8 is out, who played the last three minutes of each quarter. Two who weren't in that game
    # are in uniform: one to play 8's 12 minutes and one to play 6 of the first starter's.
    base = {player_id: steps for player_id, steps in played.steps_of().items() if player_id != 8}
    budget = base | {1: 60, NEW: 24, 10: 12}
    # NEW has usually come on as 8 left, so he takes 8's spells, and 10 is given part of a spell
    # of the teammate with minutes to spare.
    fives = edited(played, STARTERS, budget, _Pairs({8: {NEW: 2.0}}, {8: 2.0}, {}, 1.0))
    assert steps_in(fives) == budget
    # All of them but a minute, which 10 has: the minutes are fitted at the substitutions away
    # from the opening stint of each half first, and some of those are at 8's spells.
    assert in_the_spells_of_the_third_reserve(fives, NEW) >= 22
    assert in_the_spells_of_the_third_reserve(fives, 10) <= 2
    # With no pair to go by, the one whose position is like 8's takes them, though the other's
    # minutes are nearer: he keeps the most of them once the minutes are fitted.
    positions = {8: (0.0, 0.0, 1.0), NEW: (1.0, 0.0, 0.0), 10: (0.0, 0.2, 0.8)}
    by_position = edited(played, STARTERS, budget, _Pairs({}, {}, positions, 1.0))
    assert steps_in(by_position) == budget
    kept = in_the_spells_of_the_third_reserve(by_position, 10)
    assert kept >= 11 and kept > in_the_spells_of_the_third_reserve(by_position, NEW)


def test_the_spells_of_a_player_nobody_replaces_shrink_to_nothing() -> None:
    played = rotation()
    # 8 is out and nobody new is in uniform: his 24 steps go to the seven who play.
    budget = {1: 80, 2: 96, 3: 96, 4: 52, 5: 52, 6: 52, 7: 52}
    fives = edited(played, STARTERS, budget, NO_PAIRS)
    got = steps_in(fives)
    # Each within a step of his budget: no substitution is left with two players a minute apart.
    assert set(got) == set(budget) and all(abs(got[p] - steps) <= 1 for p, steps in budget.items())
    # With five in uniform the five play every step.
    alone = dict.fromkeys(STARTERS, STEPS)
    assert steps_in(edited(played, STARTERS, alone, NO_PAIRS)) == alone


def test_a_substitution_is_made_where_there_is_none_to_move() -> None:
    played = rotation()
    # 2 and 3 never sat that night, and tonight each is to sit for 12 minutes: nobody came on for
    # them, so somebody does now, in the middle of their spells.
    budget = {1: 72, 2: 72, 3: 72, 4: 56, 5: 56, 6: 56, 7: 56, 8: 40}
    fives = edited(played, STARTERS, budget, NO_PAIRS)
    assert steps_in(fives) == budget
    assert sorted(fives[0]) == list(STARTERS)


NUMBERS = (
    Value("B13", "template_half_life", number=2.0),
    Value("B13", "starter_out", number=0.4),
    Value("B13", "reserve_out", number=0.7),
    Value("B13", "spread_scale", number=0.0),
    Value("B13", "pair_k", number=1.0),
)


def library(*rotations: Rotation) -> Given:
    return tables.given("B13", Rotations({LAKERS: rotations}, {LAKERS: {}}, {LAKERS: {}}))


def held(*rotations: Rotation, minutes: Mapping[int, float] | None = None) -> Context:
    """A context with eight Lakers, the first five the starters, and their rotations."""
    values = [value for value in roster(full=30.0, starters=STARTERS) if value.feature != "B3"]
    given = minutes or dict.fromkeys(range(1, 9), 30.0)
    values += [
        Value("B3", "minutes", team_id=LAKERS, player_id=player_id, number=number)
        for player_id, number in given.items()
    ]
    values += [
        Value("B2", "started_share", team_id=LAKERS, player_id=player_id, number=float(player_id in STARTERS))
        for player_id in range(1, 9)
    ]
    return context(*values, *NUMBERS, *((library(*rotations),) if rotations else ()))


EIGHT = tuple(range(1, 9))


def test_tonight_is_stage_1_with_the_players_in_uniform_sure_to_play_and_the_rest_out() -> None:
    usual = {1: 36.0, 2: 36.0, 3: 36.0, 4: 32.0, 5: 32.0, 6: 26.0, 7: 24.0, 8: 18.0}
    game = held(minutes=usual)
    whole = tonight(game, LAKERS, dict.fromkeys(EIGHT, True))
    assert whole.starters == STARTERS and whole.minutes == usual
    # With the first starter out the seven share his minutes, each held to his ceiling, and the
    # reserve who has played most starts in his place.
    short = tonight(game, LAKERS, dict.fromkeys(EIGHT, True) | {1: False})
    assert 1 not in short.minutes and short.starters == (2, 3, 4, 5, 6)
    assert sum(short.minutes.values()) == pytest.approx(240.0)
    assert all(short.minutes[player_id] > usual[player_id] for player_id in short.minutes)
    with pytest.raises(RotationError, match="4 players in uniform"):
        tonight(game, LAKERS, dict.fromkeys(EIGHT, False) | dict.fromkeys((1, 2, 3, 4), True))


def test_a_teams_templates_are_its_rotations_edited_for_who_is_in_uniform() -> None:
    usual = {1: 40.0, 2: 48.0, 3: 48.0, 4: 26.0, 5: 26.0, 6: 26.0, 7: 26.0}
    rotations = (rotation("a"), rotation("b", starters=(1, 2, 3, 4, 6), bench=(5, 7, 8)), rotation("c"))
    game = held(*rotations, minutes=usual | {8: 12.0})
    # The caller's order of players is its own: the places in the fives are places in it.
    order = (8, 7, 6, 5, 4, 3, 2, 1, 99)
    in_uniform = [player_id in usual for player_id in order]
    templates = templates_for(game, LAKERS, order, in_uniform, most=2)
    assert templates.player_ids == order and templates.fives.shape == (2, STEPS, 5)
    # The newest is heaviest: 1, less 8, one of its three reserves, who isn't in uniform. The
    # oldest is two games older, which halves it. The one between started 6 for 5 and is third.
    assert templates.game_ids == ("c", "a") and templates.weights == pytest.approx([2 / 3, 1 / 3])
    for fives, steps in zip(templates.fives, templates.steps, strict=True):
        assert sorted(order[place] for place in fives[0]) == list(STARTERS)
        assert (np.sort(fives, axis=1)[:, 1:] != np.sort(fives, axis=1)[:, :-1]).all()
        played = np.bincount(fives.ravel(), minlength=len(order))
        assert played[order.index(8)] == 0 and played[order.index(99)] == 0
        assert np.abs(played - steps).max() <= 1 and steps.sum() == 5 * STEPS
        # With no spread drawn each plays his stage 1 minutes: 8 is out, and the seven were
        # already at regulation's 240.
        assert {order[place]: int(count) for place, count in enumerate(steps) if count} == {
            player_id: int(2 * minutes) for player_id, minutes in usual.items()
        }
    chance = on_the_floor(templates)
    assert chance.shape == (len(order), STEPS) and chance.sum(axis=0) == pytest.approx(np.full(STEPS, 5.0))
    assert chance[order.index(2)] == pytest.approx(np.ones(STEPS))
    # The same question has the same answer, and a stream of the caller's own is used if given.
    again = templates_for(game, LAKERS, order, in_uniform, most=2)
    assert np.array_equal(again.fives, templates.fives)
    with pytest.raises(RotationError, match="no rotation"):
        templates_for(held(minutes=usual), LAKERS, order, in_uniform)
    # A team with none of its own starts from rotations it is lent, edited for its players; one with
    # its own never reads them.
    lent = templates_for(held(minutes=usual), LAKERS, order, in_uniform, borrowed=[rotation("x")])
    assert (
        lent.game_ids == ("x",)
        and np.abs(np.bincount(lent.fives[0].ravel(), minlength=9) - lent.steps[0]).max() <= 1
    )
    assert templates_for(game, LAKERS, order, in_uniform, most=2, borrowed=[rotation("x")]).game_ids == (
        "c",
        "a",
    )


def test_each_template_is_given_a_night_of_its_own() -> None:
    usual = {1: 36.0, 2: 36.0, 3: 36.0, 4: 32.0, 5: 32.0, 6: 26.0, 7: 24.0, 8: 18.0}
    spreads = [Value("B1", "spread", team_id=LAKERS, player_id=player_id, number=4.0) for player_id in EIGHT]
    entered = [Value("B1", "entered_share", team_id=LAKERS, player_id=8, number=0.5)]
    values = [
        value
        for value in held(*[rotation(str(place)) for place in range(30)], minutes=usual).values
        if value.name != "spread_scale" and not (value.feature == "B1" and value.name == "spread")
    ]
    game = context(
        *values,
        *spreads,
        *entered,
        Value("B13", "spread_scale", number=1.0),
        library(*[rotation(str(place)) for place in range(30)]),
    )
    templates = templates_for(game, LAKERS, EIGHT, [True] * 8, np.random.default_rng(3))
    minutes = templates.steps / 2
    assert len(templates.weights) == 30 and templates.weights.sum() == pytest.approx(1.0)
    assert (templates.steps.sum(axis=1) == 5 * STEPS).all()
    # The first starter's minutes vary from night to night around his 36, and the eighth man
    # enters about half the time.
    assert 2.0 < minutes[:, 0].std() < 6.0 and abs(minutes[:, 0].mean() - 36.0) < 2.5
    assert 8 <= (templates.steps[:, 7] > 0).sum() <= 22


def test_a_rotation_with_the_bench_emptied_ends_as_a_game_still_to_be_won() -> None:
    deep = [[6, 7, 8, 9, 10]] * 16
    blown = Rotation("b", date(2026, 1, 12), 2025, 30, spells_of([*night()[:80], *deep]), (), 80)
    other = rotation("c", starters=(1, 2, 3, 4, 6), bench=(5, 7, 8))
    restated = neutral([other, blown, rotation("a")])
    # The two the bench wasn't emptied in are as they were. The one it was is its own for 80
    # steps and then the nearest with the same starters: the one after it, and not the one before.
    assert restated[0] is other and restated[2] == rotation("a")
    assert restated[1].emptied is None and restated[1].game_id == "b"
    assert restated[1].fives() == night()
    # With only another five's game to take the rest from, it takes that one's.
    assert neutral([other, blown])[1].fives() == [*night()[:80], *other.fives()[80:]]
    # And with no other game it is left as it was played.
    assert neutral([blown]) == [blown]


def test_garbage_time_is_taken_out_of_a_templates_budget() -> None:
    deep = [[6, 7, 8, 9, 10]] * 16
    blown = Rotation("b", date(2026, 1, 12), 2025, 30, spells_of([*night()[:80], *deep]), (), 80)
    played = [rotation("a"), blown]
    garbage = garbage_time(played, neutral(played), 1e9)
    # 9 and 10 entered only with the game decided, so neither enters a game still to be won.
    assert garbage.entering[9] == 0.0 and garbage.entering[10] == 0.0
    assert 9 not in garbage.minutes and garbage.entering[1] == 1.0
    # 2 and 3 play the whole of a usual night and lost eight minutes of one game in two to it.
    assert garbage.minutes[2] == pytest.approx(4.0) and garbage.minutes[3] == pytest.approx(4.0)
    # The reserves' usual last eight minutes have four of them on for part: 8 gave up a minute
    # and a half of his usual night to play all eight with the game decided.
    usual, was = steps_in(night()), steps_in([*night()[:80], *deep])
    assert garbage.minutes[8] == pytest.approx((usual[8] - was[8]) / 2 / 2)
    assert garbage.minutes[8] < 0 < garbage.minutes[1]
    # With a short half-life the older game hardly counts.
    newest = garbage_time(played, neutral(played), 0.1)
    assert newest.minutes[2] == pytest.approx(8.0, abs=0.01)
    # A team that never emptied its bench has nothing to take out.
    whole = garbage_time([rotation("a")], [rotation("a")], 15.0)
    assert set(whole.entering.values()) == {1.0} and set(whole.minutes.values()) == {0.0}

    # In the templates: the two never enter by their chance, however high stage 1 has it, and a
    # regular's budget is above his stage 1 minutes.
    minutes = {1: 30.0, 2: 40.0, 3: 40.0, 4: 26.0, 5: 26.0, 6: 26.0, 7: 26.0, 8: 20.0}
    game = held(*played, minutes=minutes)
    order = (*EIGHT, 9, 10)
    extra = [Value("B3", "minutes", team_id=LAKERS, player_id=player_id, number=6.0) for player_id in (9, 10)]
    game = context(*game.values, *extra, *game.tables)
    templates = templates_for(game, LAKERS, order, [True] * 10)
    assert (templates.steps[:, 8:] == 0).all()
    assert (templates.steps[:, 0] > 60).all() and (templates.steps[:, 7] < 40).all()


def test_a_half_opens_with_its_five_and_keeps_them_to_its_first_substitution_whatever_the_budget() -> None:
    # A night in which a reserve plays the end of the first half and a starter takes his seat as
    # the second opens, and the five play together for seven minutes of each half.
    s1, s2, s3, s4, s5, b1, b2, b3 = 1, 2, 3, 4, 5, 6, 7, 8
    half = (
        [[s1, s2, s3, s4, s5]] * 14
        + [[s1, s2, s3, b1, b2]] * 10
        + [[s2, s3, b1, b2, b3]] * 14
        + [[s1, s2, s4, s5, b1]] * 10
    )
    fives = [sorted(five) for five in half + half]
    played = Rotation("h", date(2026, 1, 10), 2025, 5, spells_of(fives), tuple(range(1, 9)))
    generator = np.random.default_rng(3)
    for _ in range(40):
        # Each player's budget is moved up to four minutes either way, and one who wasn't in that
        # game plays three to six minutes of it.
        budget = {
            player_id: max(steps + int(generator.integers(-8, 9)), 2)
            for player_id, steps in played.steps_of().items()
        }
        budget[NEW] = int(generator.integers(6, 13))
        while sum(budget.values()) != 5 * STEPS:
            player_id = int(generator.integers(1, 9))
            budget[player_id] += 1 if sum(budget.values()) < 5 * STEPS else -1 if budget[player_id] > 2 else 0
        got = edited(played, STARTERS, budget, NO_PAIRS)
        for opening in (0, 48):
            assert all(sorted(got[step]) == list(STARTERS) for step in range(opening, opening + 14))
        assert NEW in {player_id for five in got for player_id in five}


def test_a_budget_is_fitted_away_from_the_opening_stint_of_each_half() -> None:
    played = rotation()
    # The two starters who sit at six minutes of each quarter are to play two minutes more, and
    # the two who come on for them two minutes less. Their substitutions at six minutes of the
    # second and fourth quarters move, and those of the first and third stay where they were.
    budget = played.steps_of() | {4: 52, 5: 52, 6: 44, 7: 44}
    fives = edited(played, STARTERS, budget, NO_PAIRS)
    assert steps_in(fives) == budget
    for opening in (0, 48):
        assert all(sorted(fives[step]) == list(STARTERS) for step in range(opening, opening + 12))
        assert 4 not in fives[opening + 12] and 5 not in fives[opening + 12]


def test_the_starting_five_stay_together_late_in_a_half_where_the_budget_can_be_fitted_elsewhere() -> None:
    # The starters open each half, 5 sits for 6 at seven minutes and 4 for 7 at thirteen, and the
    # five are back together for the last six minutes of the half.
    half = (
        [[1, 2, 3, 4, 5]] * 14
        + [[1, 2, 3, 4, 6]] * 12
        + [[1, 2, 3, 6, 7]] * 2
        + [[1, 2, 3, 5, 7]] * 4
        + [[1, 2, 3, 6, 7]] * 2
        + [[1, 2, 3, 4, 6]] * 2
        + [[1, 2, 3, 4, 5]] * 12
    )
    fives = [sorted(five) for five in half + half]
    played = Rotation("t", date(2026, 1, 10), 2025, 5, spells_of(fives), tuple(range(1, 8)))
    steps = played.steps_of()
    # 6 is to play two minutes more and 5 two minutes less. The longest spell to take them from is
    # the five's together at the end of each half, and the fit takes them from 5's short spell in
    # the middle of it instead.
    budget = steps | {5: steps[5] - 4, 6: steps[6] + 4}
    got = edited(played, STARTERS, budget, NO_PAIRS)
    assert steps_in(got) == budget
    for late in (36, 84):
        assert all(sorted(got[step]) == list(STARTERS) for step in range(late, late + 12))


def test_a_budget_gives_everyone_who_plays_a_step_and_still_adds_up_to_the_game() -> None:
    # A deep bench of heavy minutes scales everyone down past half, and three who play a minute
    # each are left below a step: each still has one, and the five on the floor at every step
    # stay five.
    for seed in range(1000):
        random = np.random.default_rng(seed)
        count = int(random.integers(16, 21))
        ids = range(1, count + 1)
        minutes = {
            player_id: 1.0 if player_id > count - 3 else float(random.uniform(30, 48)) for player_id in ids
        }
        flat = dict.fromkeys(ids, 1.0)
        tonight_ = Night(
            LAKERS, (1, 2, 3, 4, 5), minutes, dict.fromkeys(ids, 48.0), flat, dict.fromkeys(ids, 0.0)
        )
        budget = _budget(tonight_, 1.0, np.random.default_rng(seed))
        assert sum(budget.values()) == ON_THE_FLOOR * STEPS and min(budget.values()) >= 1, seed
