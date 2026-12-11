"""What the five on offense add to how long a chance takes, beyond their team's pace."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.models.errors import ModelError
from swish.models.lineup_pace import lineup_pace_of, more_seconds
from swish.models.tempo import first_chance_seconds, length_scale, tempo
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_tempo import LEAGUE, team

# Six Lakers and what each adds to a first chance, in seconds.
EFFECTS = {11: -0.4, 12: -0.1, 13: 0.0, 14: 0.2, 15: 0.3, 16: 1.0}


def context(*held: Value, weight: float | None = 0.5) -> Context:
    values = (
        *LEAGUE,
        *(() if weight is None else (make_value("F8", "lineup_weight", number=weight),)),
        *(
            make_value("F8", "pace_effect", LAKERS, player_id, effect)
            for player_id, effect in EFFECTS.items()
        ),
        make_value("F8", "usual_lineup_pace", LAKERS, None, 0.2),
        make_value("F8", "usual_lineup_pace", NUGGETS, None, None),
        *held,
    )
    return context_of(GAME, eastern(GAME.game_date, 17), values, stage=2)


def test_a_five_adds_the_sum_of_its_effects_less_what_its_team_usually_has() -> None:
    given = lineup_pace_of(context(), [11, 12, 13, 14, 15, 16, 99])
    assert given.player_ids == (11, 12, 13, 14, 15, 16, 99)
    # A player the context says nothing of has no effect.
    assert given.effects == pytest.approx([-0.4, -0.1, 0.0, 0.2, 0.3, 1.0, 0.0])
    assert given.usual == {LAKERS: 0.2} and given.weight == 0.5
    fives = np.array([[0, 1, 2, 3, 4], [5, 1, 2, 3, 4], [0, 1, 2, 3, 6]])
    # The first five sums to 0.0, the second to 1.4 and the third to -0.3. Half is used.
    assert more_seconds(given, LAKERS, fives) == pytest.approx([0.5 * -0.2, 0.5 * 1.2, 0.5 * -0.5])
    # One team for each chance says the same, and a team with no usual sum is moved by nothing.
    teams = np.array([LAKERS, NUGGETS, CELTICS])
    assert more_seconds(given, teams, fives) == pytest.approx([-0.1, 0.0, 0.0])
    with pytest.raises(ModelError, match="five places for each chance"):
        more_seconds(given, LAKERS, fives[:, :4])


def test_no_five_moves_a_chance_out_of_all_measure_and_a_context_without_it_moves_nothing() -> None:
    far = lineup_pace_of(
        context(make_value("F8", "pace_effect", LAKERS, 17, 40.0), weight=1.0), [17, 11, 12, 13, 14]
    )
    assert more_seconds(far, LAKERS, np.array([[0, 1, 2, 3, 4]])) == pytest.approx([3.0])
    slow = lineup_pace_of(
        context(make_value("F8", "pace_effect", LAKERS, 17, -40.0), weight=1.0), [17, 11, 12, 13, 14]
    )
    assert more_seconds(slow, LAKERS, np.array([[0, 1, 2, 3, 4]])) == pytest.approx([-3.0])
    without = lineup_pace_of(
        context_of(GAME, eastern(GAME.game_date, 17), LEAGUE, stage=2), [11, 12, 13, 14, 15]
    )
    assert without.weight == 0.0 and without.usual == {}
    assert more_seconds(without, LAKERS, np.array([[0, 1, 2, 3, 4]])) == pytest.approx([0.0])
    # With none of it used nothing is moved.
    unused = lineup_pace_of(context(weight=0.0), [16, 12, 13, 14, 15])
    assert more_seconds(unused, LAKERS, np.array([[0, 1, 2, 3, 4]])) == pytest.approx([0.0])


def test_the_length_of_a_chance_takes_the_fives_seconds_beside_the_two_teams() -> None:
    held = context(
        team(LAKERS, "E1", "offense_seconds", 13.0),
        team(NUGGETS, "E1", "defense_seconds", 14.5),
    )
    given = tempo(held)
    assert given is not None
    alone = first_chance_seconds(given, LAKERS, NUGGETS)
    paced = lineup_pace_of(held, [16, 12, 13, 14, 15])
    more = float(more_seconds(paced, LAKERS, np.array([[0, 1, 2, 3, 4]]))[0])
    assert more == pytest.approx(0.5 * (1.4 - 0.2))
    assert first_chance_seconds(given, LAKERS, NUGGETS, more) == pytest.approx(alone + more)
    assert length_scale(given, LAKERS, NUGGETS, more) == pytest.approx((alone + more) / given.league_seconds)
    # Without it, and with nothing added, the two teams' pace stands alone.
    assert first_chance_seconds(given, LAKERS, NUGGETS, 0.0) == alone
    assert length_scale(given, LAKERS, NUGGETS) == pytest.approx(alone / given.league_seconds)
    # What the five adds is held within the same bounds as what the teams do.
    assert first_chance_seconds(given, LAKERS, NUGGETS, 400.0) == pytest.approx(1.5 * given.league_seconds)
