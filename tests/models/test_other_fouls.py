"""The fouls that aren't on a shot: whether a chance has one, who is charged and who drew it."""

import numpy as np
import pytest

from swish.features import Value
from swish.models.other_fouls import (
    charged,
    drawer,
    foul_chance,
    of_the_league,
    offensive_foul,
    other_fouls_of,
    own_foul,
    to_the_line,
)
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import context

IDS = tuple(range(1, 11))
OFFENSE, DEFENSE = np.array([[0, 1, 2, 3, 4]]), np.array([[5, 6, 7, 8, 9]])


def values(drawn_weight: float = 1.0, committed_weight: float = 1.0) -> list[Value]:
    """The league has a foul not on a shot on one chance in ten, a drawer named for 0.016 of a
    chance for each of five and a defender charged for 0.02. Player 1 draws twice the league's
    and player 6 commits three times it."""
    return [
        Value("C6", "league_other_fouls", number=0.1),
        Value("C6", "league_other_foul_drawn_rate", number=0.016),
        Value("C6", "league_at_the_line", number=0.03),
        Value("C6", "league_own_fouls", number=0.005),
        Value("C6", "lineup_weight", number=drawn_weight),
        Value("C6", "other_foul_drawn_rate", team_id=LAKERS, player_id=1, number=0.032),
        Value("D7", "league_other_foul_rate", number=0.02),
        Value("D7", "other_lineup_weight", number=committed_weight),
        Value("D7", "other_foul_rate", team_id=NUGGETS, player_id=6, number=0.06),
        Value("D7", "league_offensive_foul_share", number=0.3),
        Value("D7", "offensive_foul_share", team_id=LAKERS, player_id=2, number=0.6),
    ]


def test_a_context_lays_the_rates_out_by_place() -> None:
    given = other_fouls_of(context(*values()), IDS)
    assert given is not None and given.player_ids == IDS
    assert given.drawn.tolist() == pytest.approx([0.032] + [0.016] * 9)
    assert given.committed.tolist() == pytest.approx([0.02] * 5 + [0.06] + [0.02] * 4)
    assert (given.fouls, given.at_the_line, given.own_fouls) == (0.1, 0.03, 0.005)
    assert to_the_line(given) == pytest.approx(0.3) and own_foul(given) == 0.005
    # With nothing of C6 there is nothing to draw.
    assert other_fouls_of(context(*[value for value in values() if value.feature != "C6"]), IDS) is None


def test_the_two_fives_move_the_chance_of_a_foul() -> None:
    given = other_fouls_of(context(*values()), IDS)
    assert given is not None
    league = of_the_league(given)
    assert foul_chance(league, OFFENSE, DEFENSE).tolist() == pytest.approx([0.1])
    # The offense draws six fifths of five average players' fouls and the defense commits seven
    # fifths: the odds of one in nine are multiplied by both.
    odds = (1 / 9) * (6 / 5) * (7 / 5)
    assert foul_chance(given, OFFENSE, DEFENSE).tolist() == pytest.approx([odds / (1 + odds)])
    # The other way round nobody is above the league's.
    assert foul_chance(given, DEFENSE, OFFENSE).tolist() == pytest.approx([0.1])
    # A weight of a half moves the odds by the root of a ratio, and none leaves them.
    half = other_fouls_of(context(*values(0.5, 0.0)), IDS)
    assert half is not None
    odds = (1 / 9) * (6 / 5) ** 0.5
    assert foul_chance(half, OFFENSE, DEFENSE).tolist() == pytest.approx([odds / (1 + odds)])


def test_who_is_charged_and_who_drew_it_are_by_each_players_own_rate() -> None:
    given = other_fouls_of(context(*values()), IDS)
    assert given is not None
    assert charged(given, DEFENSE).tolist() == [pytest.approx([3 / 7, 1 / 7, 1 / 7, 1 / 7, 1 / 7])]
    assert drawer(given, OFFENSE).tolist() == [pytest.approx([2 / 6, 1 / 6, 1 / 6, 1 / 6, 1 / 6])]
    many = np.repeat(DEFENSE, 3, axis=0)
    assert charged(given, many).shape == (3, 5) and charged(given, many).sum(
        axis=1
    ).tolist() == pytest.approx([1.0] * 3)


def test_a_turnover_without_a_steal_is_an_offensive_foul_by_the_players_own_share() -> None:
    given = other_fouls_of(context(*values()), IDS)
    assert given is not None
    assert offensive_foul(given, np.array([1, 0, 9])).tolist() == pytest.approx([0.6, 0.3, 0.3])
    assert offensive_foul(of_the_league(given), np.array([1])).tolist() == pytest.approx([0.3])
