"""Rosters and plans: who has a place, and which five are on the floor at each half minute."""

import numpy as np
import pytest

from swish.simulator.errors import SimulatorError
from swish.simulator.rotation import (
    AWAY,
    HOME,
    Plan,
    Roster,
    Stint,
    fits,
    made_up,
    replayed,
    roster_of,
)

STARTERS = (11, 12, 13, 14, 15)
VISITORS = (21, 22, 23, 24, 25)


def test_a_roster_gives_each_player_a_place_and_the_shorter_team_empty_ones() -> None:
    roster = roster_of(1, 2, [11, 12, 13, 14, 15, 16], [21, 22, 23, 24, 25])
    assert roster.places == 6 and roster.team_ids == (1, 2)
    assert roster.player_ids[AWAY].tolist() == [21, 22, 23, 24, 25, 0]
    assert roster.held[HOME].all() and roster.held[AWAY].tolist() == [True] * 5 + [False]


def test_a_roster_needs_five_players_a_team_each_named_once() -> None:
    with pytest.raises(SimulatorError, match="Team 2 needs five players"):
        roster_of(1, 2, STARTERS, [21, 22, 23, 24])
    with pytest.raises(SimulatorError, match="Team 1 needs five players"):
        roster_of(1, 2, [11, 11, 12, 13, 14, 15], VISITORS)
    with pytest.raises(SimulatorError, match="two teams' players"):
        Roster((1, 2), np.zeros((2, 4), dtype=np.int64))


def test_a_plan_covers_a_whole_game_with_five_different_places_a_team() -> None:
    fives = np.tile(np.arange(5), (96, 2, 1))
    assert Plan(fives).steps == 96 and Plan(np.tile(np.arange(5), (116, 2, 1))).steps == 116
    for steps in (95, 100):
        with pytest.raises(SimulatorError, match=f"this one has {steps}"):
            Plan(np.tile(np.arange(5), (steps, 2, 1)))
    twice = fives.copy()
    twice[40, 1] = [0, 1, 2, 3, 3]
    with pytest.raises(SimulatorError, match="five different places"):
        Plan(twice)
    with pytest.raises(SimulatorError, match="five places for each of two teams"):
        Plan(fives[:, :, :4])


def test_an_overtime_past_a_plans_end_is_played_by_its_last_five() -> None:
    plan = made_up(10)
    assert (plan.at(95) == plan.at(96)).all() and (plan.at(95) == plan.at(140)).all()


def test_a_plan_must_fit_its_roster() -> None:
    roster = roster_of(1, 2, [*STARTERS, 16, 17], VISITORS)
    plan = Plan(np.tile(np.arange(5), (96, 2, 1)))
    fits(plan, roster)
    sixth = plan.fives.copy()
    sixth[10, AWAY, 4] = 5
    with pytest.raises(SimulatorError, match="a place of team 2 on the floor that nobody has"):
        fits(Plan(sixth), roster)
    sixth[10, AWAY, 4] = 9
    with pytest.raises(SimulatorError, match="a place of team 2"):
        fits(Plan(sixth), roster)


def test_the_made_up_plan_gives_starters_two_thirds_of_each_quarter() -> None:
    plan = made_up(10)
    seconds = plan.seconds(10)
    assert seconds[HOME].tolist() == [1920] * 5 + [960] * 5 and (seconds[HOME] == seconds[AWAY]).all()
    assert plan.at(0).tolist() == [[0, 1, 2, 3, 4]] * 2
    with_overtime = made_up(10, overtimes=2)
    assert with_overtime.steps == 116 and with_overtime.at(110).tolist() == plan.at(0).tolist()
    with pytest.raises(SimulatorError, match="needs ten places"):
        made_up(9)


def test_a_replayed_plan_moves_each_substitution_to_the_nearest_half_minute() -> None:
    # The home team's sixth man comes on for its first 100 seconds in, and its seventh for its
    # second at 1,000. The visitors never change.
    stints = [
        Stint(0.0, 100.0, STARTERS, VISITORS),
        Stint(100.0, 1000.0, (16, 12, 13, 14, 15), VISITORS),
        Stint(1000.0, 2880.0, (16, 17, 13, 14, 15), VISITORS),
    ]
    roster, plan = replayed(1, 2, stints[::-1])
    # A team's places go to its players in the order they first came on.
    assert roster.player_ids.tolist() == [[11, 12, 13, 14, 15, 16, 17], [21, 22, 23, 24, 25, 0, 0]]
    assert plan.steps == 96
    # The step from 90 to 120 seconds has the second stint for 20 of its 30 seconds, so the change
    # at 100 is made at 90. The one at 1,000 is nearer 990 than 1,020.
    assert plan.at(2)[HOME].tolist() == [0, 1, 2, 3, 4] and plan.at(3)[HOME].tolist() == [1, 2, 3, 4, 5]
    assert plan.at(32)[HOME].tolist() == [1, 2, 3, 4, 5] and plan.at(33)[HOME].tolist() == [2, 3, 4, 5, 6]
    assert plan.seconds(7)[HOME].tolist() == [90, 990, 2880, 2880, 2880, 2790, 1890]
    assert plan.seconds(7)[AWAY].tolist() == [2880] * 5 + [0, 0]


def test_a_replayed_plan_covers_the_overtimes_the_game_went_to() -> None:
    stints = [Stint(0.0, 2880.0, STARTERS, VISITORS), Stint(2880.0, 3480.0, STARTERS, (26, 22, 23, 24, 25))]
    roster, plan = replayed(1, 2, stints)
    assert plan.steps == 96 + 20 and plan.at(96)[AWAY].tolist() == [1, 2, 3, 4, 5]
    assert roster.player_ids[AWAY].tolist() == [21, 22, 23, 24, 25, 26]


def test_a_gap_between_stints_is_played_by_the_ten_before_it() -> None:
    stints = [Stint(0.0, 60.0, STARTERS, VISITORS), Stint(120.0, 2880.0, (16, 12, 13, 14, 15), VISITORS)]
    _, plan = replayed(1, 2, stints)
    assert plan.at(3)[HOME].tolist() == [0, 1, 2, 3, 4] and plan.at(4)[HOME].tolist() == [1, 2, 3, 4, 5]


def test_stints_that_arent_a_whole_game_of_five_a_side_cant_be_replayed() -> None:
    with pytest.raises(SimulatorError, match="no stints"):
        replayed(1, 2, [])
    with pytest.raises(SimulatorError, match="has 4 players"):
        replayed(1, 2, [Stint(0.0, 2880.0, STARTERS[:4], VISITORS)])
    with pytest.raises(SimulatorError, match="no whole game"):
        replayed(1, 2, [Stint(0.0, 2000.0, STARTERS, VISITORS)])
    with pytest.raises(SimulatorError, match="no whole game"):
        replayed(1, 2, [Stint(0.0, 3000.0, STARTERS, VISITORS)])
    with pytest.raises(SimulatorError, match="first half minute"):
        replayed(1, 2, [Stint(40.0, 2880.0, STARTERS, VISITORS)])
