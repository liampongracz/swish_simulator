"""How much more often a defense fouls than its defenders' own rates give, from the team's own
tendency."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.features.offense import ZONES
from swish.models import against, laid_out
from swish.models.other_fouls import OtherFouls, foul_chance
from swish.models.team_fouls import more_other_fouls, more_shooting_fouls, of_the_league, team_fouls
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_laid_out import ORDER, made_up_models, some_chances


def team(team_id: int, name: str, number: float) -> Value:
    return make_value("E5", name, team_id, None, number)


def context(*held: Value, weight: float = 0.5) -> Context:
    return context_of(
        GAME, eastern(GAME.game_date, 17), (make_value("E5", "weight", number=weight), *held), stage=2
    )


LEAGUE = (
    make_value("E5", "league_shooting_fouls_beyond", number=0.01),
    make_value("E5", "league_other_fouls_beyond", number=-0.02),
)


def log_odds(chance: np.ndarray) -> np.ndarray:
    logged: np.ndarray = np.log(chance / (1 - chance))
    return logged


def test_a_defense_adds_its_own_effect_against_the_leagues_times_the_weight() -> None:
    given = team_fouls(
        context(
            *LEAGUE,
            team(LAKERS, "shooting_fouls_beyond", 0.21),
            team(LAKERS, "other_fouls_beyond", -0.12),
            team(NUGGETS, "other_fouls_beyond", 0.18),
        )
    )
    assert given is not None
    assert more_shooting_fouls(given, LAKERS) == pytest.approx(0.5 * 0.2)
    assert more_other_fouls(given, LAKERS) == pytest.approx(0.5 * -0.1)
    assert more_other_fouls(given, NUGGETS) == pytest.approx(0.5 * 0.2)
    # A team the context says nothing of adds nothing, and nor does any with every team at the league's.
    assert more_shooting_fouls(given, NUGGETS) == 0.0 and more_other_fouls(given, CELTICS) == 0.0
    assert more_shooting_fouls(of_the_league(given), LAKERS) == 0.0
    # No team moves the log odds out of all measure.
    wild = team_fouls(context(*LEAGUE, team(LAKERS, "shooting_fouls_beyond", 9.0), weight=1.0))
    assert wild is not None and more_shooting_fouls(wild, LAKERS) == 1.0


def test_a_context_without_the_feature_or_with_one_kind_of_foul_alone() -> None:
    assert team_fouls(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)) is None
    # Before the league has had a foul only the weight is given.
    assert team_fouls(context(make_value("E5", "league_shooting_fouls_beyond"))) is None
    # With the league's number for one kind alone, the other adds nothing.
    given = team_fouls(context(LEAGUE[0], team(LAKERS, "shooting_fouls_beyond", 0.21), weight=1.0))
    assert given is not None
    assert more_shooting_fouls(given, LAKERS) == pytest.approx(0.2)
    assert more_other_fouls(given, LAKERS) == 0.0


def test_the_shooting_foul_is_moved_in_log_odds_for_every_zone() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, _, running = some_chances()
    shooter = offense[:, 0]
    alone = laid_out.fouled(laid, shooter, defense)
    more = np.linspace(-0.3, 0.3, len(shooter))
    moved = laid_out.fouled(laid, shooter, defense, more)
    assert log_odds(moved) == pytest.approx(log_odds(alone) + more[:, None])
    assert log_odds(laid_out.fouled(laid, shooter, defense, 0.2)) == pytest.approx(log_odds(alone) + 0.2)
    assert laid_out.fouled(laid, shooter, defense, 0.0) == pytest.approx(alone)
    # The zones of the tries are still the whole of them, and move with the fouls.
    tries = laid_out.tries(laid, shooter, defense, running, None, more)
    assert tries.sum(axis=1) == pytest.approx(np.ones(len(shooter)))
    assert not np.allclose(tries, laid_out.tries(laid, shooter, defense, running))
    assert laid_out.tries(laid, shooter, defense, running, None, 0.0) == pytest.approx(
        laid_out.tries(laid, shooter, defense, running)
    )
    # The draw for one try says the same.
    player_id = ORDER[shooter[0]]
    defenders = [ORDER[place] for place in defense[0]]
    for at, zone in enumerate(ZONES):
        one = against.fouled(rates, defended, player_id, zone, defenders, float(more[0]))
        assert one == pytest.approx(moved[0, at])
    plain = against.fouled_on(rates, defended, player_id, 2, defenders)
    with_the_team = against.fouled_on(rates, defended, player_id, 2, defenders, 0.25)
    assert np.log(with_the_team / (1 - with_the_team)) == pytest.approx(np.log(plain / (1 - plain)) + 0.25)
    assert against.fouled_on(rates, defended, player_id, 2, defenders, 0.0) == plain


def test_the_foul_not_on_a_shot_is_moved_in_log_odds() -> None:
    given = OtherFouls(
        tuple(range(10)),
        np.linspace(0.01, 0.03, 10),
        np.linspace(0.03, 0.01, 10),
        np.full(10, 0.2),
        0.2,
        0.02,
        0.02,
        0.1,
        0.02,
        0.01,
        1.0,
        1.0,
    )
    offense, defense = np.array([[0, 1, 2, 3, 4]] * 2), np.array([[5, 6, 7, 8, 9]] * 2)
    alone = foul_chance(given, offense, defense)
    moved = foul_chance(given, offense, defense, np.array([0.3, -0.3]))
    assert log_odds(moved) == pytest.approx(log_odds(alone) + np.array([0.3, -0.3]))
    assert log_odds(foul_chance(given, offense, defense, 0.1)) == pytest.approx(log_odds(alone) + 0.1)
    assert foul_chance(given, offense, defense, 0.0) == pytest.approx(alone)
