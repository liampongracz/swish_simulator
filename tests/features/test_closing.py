"""Closing role (B8): who plays the last five minutes of a close game, on made-up games."""

from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.features.closing import (
    FIRST_STEP,
    RANKS,
    ClosingFives,
    closers_of,
    closing_five,
    is_close,
    late_steps,
)
from swish.features.rotations import Rotation, spells_of
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_game,
    add_player_game,
    batch,
    database,
)
from tests.features.test_rotations import (
    BOSTON,
    GAME,
    GAME_DAY,
    STARTERS,
    WHOLE,
    add_rotation,
    build,
    without,
)

SIXTH, SEVENTH = 16, 17
# The sixth man closes in place of 15, on from 40 minutes in.
CLOSERS = without(STARTERS, 15, SIXTH)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def rotation(fives: list[list[int]], late_margin: int | None, available: tuple[int, ...] = ()) -> Rotation:
    return Rotation("g", date(2026, 1, 1), 2025, 0, spells_of(fives), available, None, late_margin)


def test_the_closing_five_played_the_most_of_the_last_five_minutes() -> None:
    assert FIRST_STEP == 86
    # 15 plays the first four of the last ten steps and the sixth man the other six.
    fives = [list(STARTERS)] * 90 + [sorted(CLOSERS)] * 6
    assert late_steps(fives) == {11: 10, 12: 10, 13: 10, 14: 10, 15: 4, 16: 6}
    assert closing_five(fives) == (11, 12, 13, 14, 16)
    # Five steps each: the one on the floor at the end is the closer.
    assert closing_five([list(STARTERS)] * 91 + [sorted(CLOSERS)] * 5) == (11, 12, 13, 14, 16)
    assert closing_five([sorted(CLOSERS)] * 91 + [list(STARTERS)] * 5) == STARTERS


def test_a_finish_is_close_by_the_margin_with_five_minutes_left() -> None:
    whole = [list(STARTERS)] * 96
    assert is_close(rotation(whole, 5), 5) and is_close(rotation(whole, -5), 5)
    assert not is_close(rotation(whole, 6), 5) and not is_close(rotation(whole, None), 5)


def test_a_teams_close_finishes_are_counted_by_their_weights() -> None:
    starters = [list(STARTERS)] * 96
    sixth = [list(STARTERS)] * 90 + [sorted(CLOSERS)] * 6
    everyone = (*STARTERS, SIXTH, SEVENTH)
    rotations = [
        rotation(starters, 2, everyone),
        rotation(sixth, -4, everyone),
        rotation(sixth, 12, everyone),  # not close
        rotation(starters, 0, STARTERS),  # the sixth and seventh men weren't available
    ]
    units, players = closers_of(rotations, [1.0, 0.5, 1.0, 0.25], 5)
    assert units == {STARTERS: 1.25, (11, 12, 13, 14, 16): 0.5}
    assert players[11] == pytest.approx((1.75, 1.75))
    assert players[15] == pytest.approx((1.0 + 0.5 * 0.4 + 0.25, 1.75))
    assert players[SIXTH] == pytest.approx((0.5 * 0.6, 1.5))
    assert players[SEVENTH] == pytest.approx((0.0, 1.5))


def add_finish(paths: Paths, game_id: str, day: date, margin: int, *, sixth: bool) -> None:
    """A game at the Lakers against Boston with the Lakers ahead by ``margin`` from 40 minutes in.
    With ``sixth`` the sixth man is on for 15 from then."""
    with batch(paths):
        add_game(paths, game_id, day, CELTICS, LAKERS, score=(100, 100 + margin))
        last = CLOSERS if sixth else STARTERS
        add_rotation(
            paths, game_id, [(0.0, STARTERS), (2400.0, last)], WHOLE[BOSTON[0]], margins=[(2400.0, margin)]
        )
        add_chance(paths, game_id, 1, LAKERS, CELTICS, 11, stint=0)
        add_chance(paths, game_id, 2, LAKERS, CELTICS, 11, stint=1, start_seconds=2400.0, start_margin=margin)
        for player_id in (*STARTERS, SIXTH, SEVENTH):
            add_player_game(paths, game_id, player_id, LAKERS, 600 if player_id != SEVENTH else 0)


def test_closing_role_is_each_players_share_of_his_teams_close_finishes(paths: Paths) -> None:
    add_finish(paths, "0022500400", date(2026, 1, 5), 3, sixth=True)
    add_finish(paths, "0022500410", date(2026, 1, 7), 20, sixth=False)  # decided
    add_finish(paths, "0022500420", date(2026, 1, 9), -2, sixth=False)
    add_finish(paths, "0022500430", date(2026, 1, 12), 1, sixth=True)
    # One played on Monday the 19th is in the team's own count and not yet in the league's.
    add_finish(paths, "0022500600", date(2026, 1, 19), 4, sixth=True)
    context = build(paths, feature="B8", half_life_games=None, k=7)
    assert context.number("B8", "close_margin") == 5.0
    assert context.number("B8", "member_out") == 0.5
    assert (context.number("B8", "from_history"), context.number("B8", "hold")) == (1.0, 0.5)
    assert context.number("B8", "prior_games") == 7.0
    # The Lakers closed three of their four close finishes with the sixth man.
    assert context.number("B8", "closing_share", team_id=LAKERS, player_id=SIXTH) == pytest.approx(0.75)
    assert context.number("B8", "closing_share", team_id=LAKERS, player_id=15) == pytest.approx(0.25)
    assert context.number("B8", "closing_share", team_id=LAKERS, player_id=11) == pytest.approx(1.0)
    assert context.number("B8", "closing_share", team_id=LAKERS, player_id=SEVENTH) == pytest.approx(0.0)
    [sample] = [
        value.sample for value in context.of("B8") if value.name == "closing_share" and value.player_id == 15
    ]
    assert sample == pytest.approx(4.0)
    # Denver has no game: no value of its own.
    assert not [value for value in context.of("B8") if value.team_id == NUGGETS]
    table = context.table("B8", ClosingFives)
    assert table is not None
    assert (table.first_step, table.close_margin) == (86, 5.0)
    assert table.fives[LAKERS] == ((11, 12, 13, 14, 16), STARTERS)
    assert table.weights[LAKERS] == (3.0, 1.0) and table.fives[NUGGETS] == ()
    # The league's, as of Monday: three close finishes, and a team's first game has no order of
    # its minutes yet, which leaves two for each of the Lakers and Boston. Only those who played
    # in a game have a place in it: the sixth man is the Lakers' sixth in the one he closed, and
    # 15, their fifth, sat that one out.
    assert len(table.rank_shares) == RANKS
    assert table.rank_games[:6] == (4, 4, 4, 4, 4, 1) and table.rank_games[6:] == (0, 0, 0, 0)
    assert table.rank_shares[0] == pytest.approx(1.0)
    assert table.rank_shares[4] == pytest.approx(0.75) and table.rank_shares[5] == pytest.approx(1.0)


def test_with_no_close_finish_only_the_models_numbers_are_given(paths: Paths) -> None:
    context = build(paths, feature="B8")
    names = [value.name for value in context.of("B8")]
    assert names == ["close_margin", "from_history", "hold", "member_out", "prior_games"]
    assert context.table("B8", ClosingFives) is None
