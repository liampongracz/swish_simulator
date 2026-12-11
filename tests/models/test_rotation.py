"""The rotation timeline: a team's past rotations edited for tonight's players and minutes."""

import itertools
from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
import pytest

from swish.features import Context, Value, tables
from swish.features.rotations import STEPS, Rotation, Rotations, spells_of
from swish.features.tables import Given
from swish.models.errors import RotationError
from swish.models.rotation import (
    _Pairs,
    edited,
    fits,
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
    assert in_the_spells_of_the_third_reserve(fives, NEW) == 24
    assert in_the_spells_of_the_third_reserve(fives, 10) == 0
    # With no pair to go by, the one whose position is like 8's takes them, though the other's
    # minutes are nearer: he keeps the most of them once the minutes are fitted.
    positions = {8: (0.0, 0.0, 1.0), NEW: (1.0, 0.0, 0.0), 10: (0.0, 0.2, 0.8)}
    by_position = edited(played, STARTERS, budget, _Pairs({}, {}, positions, 1.0))
    assert steps_in(by_position) == budget
    assert in_the_spells_of_the_third_reserve(by_position, 10) == 12


def test_the_spells_of_a_player_nobody_replaces_shrink_to_nothing() -> None:
    played = rotation()
    # 8 is out and nobody new is in uniform: his 24 steps go to the seven who play.
    budget = {1: 80, 2: 96, 3: 96, 4: 52, 5: 52, 6: 52, 7: 52}
    fives = edited(played, STARTERS, budget, NO_PAIRS)
    assert steps_in(fives) == budget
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
