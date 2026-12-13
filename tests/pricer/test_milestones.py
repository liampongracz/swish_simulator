"""Double-doubles and triple-doubles counted from simulated box scores."""

from dataclasses import dataclass

import numpy as np
import pytest

from swish.pricer.milestones import milestone_chances, milestones_of

NAMES = ("seconds", "points", "oreb", "dreb", "ast", "stl", "blk")


@dataclass
class _Roster:
    team_ids: tuple[int, int]
    player_ids: np.ndarray


class _Sims:
    """As much of a run's simulations as the counting reads: by game, team and place."""

    def __init__(self, lines: dict[str, np.ndarray]) -> None:
        self.lines = lines
        self.roster = _Roster((10, 20), np.array([[1, 2], [3, 0]]))

    def stat(self, name: str) -> np.ndarray:
        return self.lines[name]


def sims() -> _Sims:
    # Four games, two teams, two places. The home team's first player: a double-double from points
    # and rebounds (6 + 4) in game 0, a triple-double in game 1, 9 points and 10 assists in game 2,
    # and he doesn't enter game 3.
    lines = {name: np.zeros((4, 2, 2), dtype=np.int16) for name in NAMES}
    lines["seconds"][:3] = 600
    lines["seconds"][3, :, 1:] = 600
    lines["points"][:, 0, 0] = (20, 12, 9, 0)
    lines["oreb"][:, 0, 0] = (6, 3, 0, 0)
    lines["dreb"][:, 0, 0] = (4, 8, 0, 0)
    lines["ast"][:, 0, 0] = (2, 10, 10, 0)
    lines["blk"][:, 0, 1] = (10, 10, 10, 10)
    lines["stl"][:, 0, 1] = (10, 0, 0, 10)
    return _Sims(lines)


def test_two_categories_of_ten_are_a_double_double_and_three_a_triple() -> None:
    doubles, triples = milestones_of(sims())  # type: ignore[arg-type]
    assert doubles[:, 0, 0].tolist() == [True, True, False, False]
    assert triples[:, 0, 0].tolist() == [False, True, False, False]
    assert doubles[:, 0, 1].tolist() == [True, False, False, True]


def test_the_chance_is_over_the_games_a_player_entered() -> None:
    found = {(one.team_id, one.player_id): one for one in milestone_chances(sims())}  # type: ignore[arg-type]
    first = found[10, 1]
    assert first.entered == 3
    assert first.double_double == pytest.approx(2 / 3) and first.triple_double == pytest.approx(1 / 3)
    second = found[10, 2]
    assert second.entered == 4 and second.double_double == pytest.approx(0.5)
    # Nobody in the visitor's second place, and its first never reaches 10 in anything.
    assert (20, 0) not in found and found[20, 3].double_double == 0.0
