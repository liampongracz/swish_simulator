"""The baseline's box score lines: a player's minutes times what he does for each minute."""

import pytest

from swish.features import Value
from swish.features.box_rates import STATS, rate_of
from swish.models import PlayerLine, player_lines
from tests.features.helpers import LAKERS
from tests.models.test_baseline import context, roster


def rates(player: int, **per_minute: float | None) -> list[Value]:
    return [
        Value("C12", rate_of(stat), team_id=LAKERS, player_id=player, number=number)
        for stat, number in per_minute.items()
    ]


def test_a_players_line_is_his_minutes_times_each_rate() -> None:
    # Eight Lakers of 30 minutes. The first scores 0.8 points and has 0.25 rebounds for each minute.
    made = context(*roster(full=30.0), *rates(1, points=0.8, rebounds=0.25, blocks=0.0))
    lines = {line.player_id: line for line in player_lines(made)}
    assert lines[1] == PlayerLine(LAKERS, 1, 30.0, {"points": 24.0, "rebounds": 7.5, "blocks": 0.0}, 1.0)
    # A player the context has no rate for has a line with his minutes and no count.
    assert lines[2] == PlayerLine(LAKERS, 2, 30.0, {}, 1.0)
    assert list(lines) == list(range(1, 9))


def test_a_line_is_for_a_game_he_plays_in_and_follows_his_minutes() -> None:
    every = dict.fromkeys(STATS, 0.1)
    # The first player is even to play. His line is for a game he plays in, and his teammates get
    # the minutes he may leave: 240 / 7.5 each.
    made = context(*roster(full=30.0, chances={1: 0.5}), *rates(1, **every), *rates(2, **every))
    lines = {line.player_id: line for line in player_lines(made)}
    assert lines[1].chance == 0.5 and lines[1].minutes == 30.0
    assert lines[1].counts == dict.fromkeys(STATS, 3.0)
    assert lines[2].minutes == 32.0 and lines[2].counts["points"] == pytest.approx(3.2)
    # A rate that is missing is left out, and the others stand.
    partly = context(*roster(full=30.0), *rates(1, points=0.5, assists=None))
    assert player_lines(partly)[0].counts == {"points": 15.0}
