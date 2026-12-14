"""Early exits (B14): how often a player leaves a game for good before it is decided, read off the
minutes of made-up games."""

import pytest

from swish.features.context import make_value
from swish.features.exits import BEFORE, LEAST_GAMES, count_exits
from swish.models.exits import exit_rate
from tests.features.helpers import context_of, eastern
from tests.models.test_baseline import GAME

HOME_FIVE, AWAY_FIVE = [1, 2, 3, 4, 5], [11, 12, 13, 14, 15]
HOME_BENCH = [6, 2, 3, 4, 5]


def stint(game_id: str, start: float, end: float, margin: int, home: list[int]) -> tuple[object, ...]:
    """One stint in EVERY_STINT's form."""
    return (game_id, False, start, margin, home, AWAY_FIVE, 10, 11, 10, 10, end, 10, 20)


def game(game_id: str, leaves_at: float | None, margin: int = 3) -> list[tuple[object, ...]]:
    """A game the home team's first player plays whole, or leaves for good at ``leaves_at``, the game
    ``margin`` apart from then."""
    if leaves_at is None:
        return [stint(game_id, 0.0, 2880.0, margin, HOME_FIVE)]
    return [
        stint(game_id, 0.0, leaves_at, 0, HOME_FIVE),
        stint(game_id, leaves_at, 2880.0, margin, HOME_BENCH),
    ]


def lines(game_id: str, seconds: float, fouls: int = 2) -> list[tuple[object, ...]]:
    return [(game_id, 1, seconds, fouls)]


def test_an_exit_is_a_regular_gone_early_from_a_close_game_well_short_of_his_minutes() -> None:
    usual = [f"g{at}" for at in range(LEAST_GAMES)]
    stints = [row for game_id in usual for row in game(game_id, None)]
    rows = [row for game_id in usual for row in lines(game_id, 2880.0)]
    # Each of these is one game after the usual ones, and only the first is an exit.
    cases = {
        "hurt": (game("hurt", 900.0), lines("hurt", 900.0)),
        "blowout": (game("blowout", 900.0, margin=25), lines("blowout", 900.0)),
        "fouled out": (game("fouled out", 900.0), lines("fouled out", 900.0, fouls=6)),
        "fourth quarter": (game("fourth quarter", 2300.0), lines("fourth quarter", 1000.0)),
        "most of his minutes": (game("most of his minutes", 2000.0), lines("most of his minutes", 2000.0)),
    }
    for name, (more_stints, more_lines) in cases.items():
        counted = count_exits(rows + more_lines, stints + more_stints)
        assert counted.exits == (1 if name == "hurt" else 0), name
    # The minutes counted are each game's first three quarters on the floor, after the usual ones.
    hurt = count_exits(rows + lines("hurt", 900.0), stints + game("hurt", 900.0))
    assert hurt.minutes == pytest.approx(900.0 / 60)
    whole = count_exits(rows + lines("whole", 2880.0), stints + game("whole", None))
    assert whole.minutes == pytest.approx(BEFORE / 60) and whole.exits == 0


def test_the_margin_he_left_at_is_his_own_stints_where_no_stint_starts_as_his_ends() -> None:
    usual = [f"g{at}" for at in range(LEAST_GAMES)]
    stints = [row for game_id in usual for row in game(game_id, None)]
    rows = [row for game_id in usual for row in lines(game_id, 2880.0)]
    # He leaves at 900 seconds with his team 25 up, and the clock skips a second before the next
    # stint starts: a game decided, so no exit, where reading no margin at all would count one.
    gap = [
        (*stint("gap", 0.0, 900.0, 0, HOME_FIVE)[:7], 40, 10, 15, 900.0, 10, 20),
        stint("gap", 901.0, 2880.0, 25, HOME_BENCH),
    ]
    assert count_exits(rows + lines("gap", 900.0), stints + gap).exits == 0
    # And at a margin of 1 it is one.
    close = [(*gap[0][:7], 16, 10, 15, 900.0, 10, 20), gap[1]]
    assert count_exits(rows + lines("gap", 900.0), stints + close).exits == 1


def test_a_player_with_too_few_games_or_minutes_is_not_counted() -> None:
    few = [f"g{at}" for at in range(LEAST_GAMES - 1)]
    stints = [row for game_id in few for row in game(game_id, None)] + game("hurt", 900.0)
    rows = [row for game_id in few for row in lines(game_id, 2880.0)] + lines("hurt", 900.0)
    assert count_exits(rows, stints).minutes == 0
    usual = [f"g{at}" for at in range(LEAST_GAMES)]
    short = [row for game_id in usual for row in lines(game_id, 600.0)] + lines("hurt", 100.0)
    stints = [row for game_id in usual for row in game(game_id, None)] + game("hurt", 100.0)
    assert count_exits(short, stints).minutes == 0


def test_the_model_reads_the_rate_for_each_second_on_the_floor() -> None:
    held = make_value("B14", "per_minute", number=0.0012, sample=800_000.0)
    context = context_of(GAME, eastern(GAME.game_date, 17), (held,), stage=2)
    assert exit_rate(context) == pytest.approx(0.0012 / 60)
    assert exit_rate(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)) == 0.0
