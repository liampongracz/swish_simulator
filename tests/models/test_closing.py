"""The closing five: who a team closes a close game with, and when."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, Value, tables
from swish.features.closing import ClosingFives
from swish.models.closing import closes, closing_chances, closing_for, closing_on, closing_shares
from swish.models.errors import RotationError
from swish.models.rotation import tonight
from tests.features.helpers import LAKERS
from tests.models.test_rotation import EIGHT, held

USUAL = {1: 36.0, 2: 36.0, 3: 34.0, 4: 32.0, 5: 30.0, 6: 28.0, 7: 24.0, 8: 20.0}
RANKS = (0.9, 0.9, 0.8, 0.8, 0.7, 0.5, 0.2, 0.1, 0.1, 0.1)
ALL = [True] * 8


def game(
    fives: tuple[tuple[int, ...], ...] = (),
    weights: tuple[float, ...] = (),
    shares: dict[int, tuple[float, float]] | None = None,
    *,
    table: bool = True,
    history: float = 1.0,
    hold: float | None = None,
) -> Context:
    """A context with eight Lakers, the fives they have closed with and each player's own share
    with its games. The model closes with the fives they have closed with, unless ``history`` is
    0."""
    base = held(minutes=USUAL)
    values = [
        Value("B8", "close_margin", number=5.0),
        Value("B8", "from_history", number=history),
        Value("B8", "member_out", number=0.5),
        *(() if hold is None else (Value("B8", "hold", number=hold),)),
        Value("B8", "prior_games", number=4.0),
        *(
            Value("B8", "closing_share", team_id=LAKERS, player_id=player_id, number=share, sample=games)
            for player_id, (share, games) in (shares or {}).items()
        ),
    ]
    closing = ClosingFives(86, 5.0, {LAKERS: fives}, {LAKERS: weights}, RANKS, (50,) * 10)
    given = (tables.given("B8", closing),) if table else ()
    return replace(base, values=(*base.values, *values), tables=(*base.tables, *given))


def test_a_players_share_is_his_own_pulled_toward_his_place_in_the_minutes() -> None:
    context = game(shares={6: (1.0, 12.0), 5: (0.25, 4.0)})
    night = tonight(context, LAKERS, dict.fromkeys(EIGHT, True))
    shares = closing_shares(context, night)
    # The sixth man is sixth in minutes, where the league's share is a half.
    assert shares[6] == pytest.approx((12.0 + 4.0 * 0.5) / 16.0)
    assert shares[5] == pytest.approx((1.0 + 4.0 * 0.7) / 8.0)
    assert shares[1] == pytest.approx(0.9) and shares[8] == pytest.approx(0.1)
    # With no table the prior is a player's minutes as a share of the game.
    bare = game(table=False)
    assert closing_shares(bare, tonight(bare, LAKERS, dict.fromkeys(EIGHT, True)))[1] == pytest.approx(0.75)


def test_a_teams_closing_fives_are_those_it_has_closed_with() -> None:
    context = game(((1, 2, 3, 4, 6), (1, 2, 3, 4, 5)), (3.0, 1.0))
    order = (8, 7, 6, 5, 4, 3, 2, 1)
    closing = closing_for(context, LAKERS, order, ALL)
    assert closing.player_ids == order and (closing.close_margin, closing.first_step) == (5.0, 86)
    # Each five by the places of its players: 6 is at place 2 and 5 at place 3.
    assert closing.fives.tolist() == [[2, 4, 5, 6, 7], [3, 4, 5, 6, 7]]
    assert closing.weights.tolist() == pytest.approx([0.75, 0.25])
    assert closing_chances(closing).tolist() == pytest.approx([0, 0, 0.75, 0.25, 1, 1, 1, 1])


def test_a_closer_who_is_out_is_replaced_by_the_likeliest_to_close() -> None:
    fives = ((1, 2, 3, 4, 6), (1, 2, 3, 4, 5), (2, 3, 4, 5, 6))
    context = game(fives, (4.0, 2.0, 1.0), shares={7: (1.0, 20.0)})
    without_one = [player_id != 1 for player_id in EIGHT]
    closing = closing_for(context, LAKERS, EIGHT, without_one)
    # 7 has closed whenever he could, and takes 1's place in the first two fives, each of which
    # counts half for it. The third is whole.
    assert closing.fives.tolist() == [[1, 2, 3, 5, 6], [1, 2, 3, 4, 5], [1, 2, 3, 4, 6]]
    assert closing.weights.tolist() == pytest.approx([2.0 / 4.0, 1.0 / 4.0, 1.0 / 4.0])
    # Two fives that come to the same five are one, and only the heaviest are kept.
    same = closing_for(game(fives[:2], (1.0, 1.0)), LAKERS, EIGHT, [p not in (5, 6) for p in EIGHT])
    assert same.fives.tolist() == [[0, 1, 2, 3, 6]] and same.weights.tolist() == [1.0]
    assert len(closing_for(context, LAKERS, EIGHT, without_one, most=2).weights) == 2


def test_a_team_with_no_close_finish_closes_with_its_largest_shares() -> None:
    closing = closing_for(game(shares={8: (1.0, 40.0)}), LAKERS, EIGHT, ALL)
    assert closing.fives.tolist() == [[0, 1, 2, 3, 7]] and closing.weights.tolist() == [1.0]
    # With nothing of B8 in the context it is the five with the most minutes, and no finish is
    # close: the five is still the one for overtime.
    bare = closing_for(held(minutes=USUAL), LAKERS, EIGHT, ALL)
    assert bare.fives.tolist() == [[0, 1, 2, 3, 4]] and bare.close_margin < 0
    assert not closes(bare, np.array([False]), np.array([0]), 90).any()
    with pytest.raises(RotationError, match="4 players in uniform"):
        closing_for(game(), LAKERS, EIGHT, [player_id <= 4 for player_id in EIGHT])


def test_a_team_closes_from_the_first_close_step_of_the_last_five_minutes_and_stays_on() -> None:
    closing = closing_for(game(), LAKERS, EIGHT, ALL)
    on = np.zeros(4, dtype=bool)
    margins = np.array([0, 5, -5, 6])
    assert not closes(closing, on, margins, 85).any()
    on = closes(closing, on, margins, 86)
    assert on.tolist() == [True, True, True, False]
    # The margin opens in the first game and closes in the last.
    assert closes(closing, on, np.array([12, 5, -5, -4]), 90).tolist() == [True, True, True, True]


def test_without_its_history_a_team_closes_with_the_five_with_the_largest_shares() -> None:
    fives = ((1, 2, 3, 4, 6), (1, 2, 3, 4, 5))
    shares = {7: (1.0, 20.0), 5: (0.0, 20.0)}
    closing = closing_for(game(fives, (3.0, 1.0), shares, history=0.0), LAKERS, EIGHT, ALL)
    # 7 has closed whenever he could and 5 never, whatever fives the team has closed with.
    assert closing.fives.tolist() == [[0, 1, 2, 3, 6]] and closing.weights.tolist() == [1.0]
    # Asked for, the fives it has closed with are still given.
    history = closing_for(game(fives, (3.0, 1.0), shares, history=0.0), LAKERS, EIGHT, ALL, from_history=True)
    assert history.fives.tolist() == [[0, 1, 2, 3, 5], [0, 1, 2, 3, 4]]
    # A context that doesn't say closes with the shares too.
    assert closing_for(held(minutes=USUAL), LAKERS, EIGHT, ALL).fives.tolist() == [[0, 1, 2, 3, 4]]


def test_a_team_holds_its_closing_five_for_a_share_of_its_finishes() -> None:
    assert closing_for(game(), LAKERS, EIGHT, ALL).hold == 1.0
    closing = closing_for(game(((1, 2, 3, 4, 5),), (1.0,), hold=0.25), LAKERS, EIGHT, ALL)
    assert closing.hold == 0.25
    assert closing_for(game(hold=1.5), LAKERS, EIGHT, ALL).hold == 1.0
    # The template has the first five on at the first step and the last five at the second.
    templates = np.zeros((8, 2))
    templates[:5, 0], templates[3:, 1] = 1.0, 1.0
    on = closing_on(closing, templates)
    assert on[:, 0].tolist() == pytest.approx([1, 1, 1, 1, 1, 0, 0, 0])
    assert on[:, 1].tolist() == pytest.approx([0.25, 0.25, 0.25, 1, 1, 0.75, 0.75, 0.75])
