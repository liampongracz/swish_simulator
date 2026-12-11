"""How much more often a rebounded miss goes to the offense than the players' shares give, from
the two teams' own tendencies."""

import math

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.models import laid_out, shares
from swish.models.crashing import crashing, more_offensive, of_the_league, to_the_offense
from swish.models.shares import DEFENSIVE, OFFENSIVE
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_laid_out import ORDER, made_up_models, some_chances

LEAGUE = make_value("E3", "league_rebounds_beyond", number=0.02)


def team(team_id: int, name: str, number: float) -> Value:
    return make_value("E3", name, team_id, None, number)


def context(*held: Value, weight: float = 0.5) -> Context:
    values = (make_value("E3", "weight", number=weight), LEAGUE, *held)
    return context_of(GAME, eastern(GAME.game_date, 17), values, stage=2)


def test_two_teams_add_their_own_effects_against_the_leagues_times_the_weight() -> None:
    given = crashing(
        context(
            team(LAKERS, "offense_rebounds_beyond", 0.22),
            team(LAKERS, "defense_rebounds_beyond", -0.08),
            team(NUGGETS, "defense_rebounds_beyond", 0.12),
        )
    )
    assert given is not None
    # The Lakers' offense is 0.2 over the league's and Denver's defense 0.1, and half is used.
    assert more_offensive(given, LAKERS, NUGGETS) == pytest.approx(0.5 * (0.2 + 0.1))
    # A team the context says nothing of adds nothing, on either side, and two such teams none.
    assert more_offensive(given, LAKERS, CELTICS) == pytest.approx(0.1)
    assert more_offensive(given, NUGGETS, LAKERS) == pytest.approx(0.5 * -0.1)
    assert more_offensive(given, CELTICS, CELTICS) == 0.0
    assert more_offensive(of_the_league(given), LAKERS, NUGGETS) == 0.0


def test_no_pair_of_teams_moves_the_log_odds_out_of_all_measure() -> None:
    given = crashing(
        context(
            team(LAKERS, "offense_rebounds_beyond", 9.0),
            team(NUGGETS, "defense_rebounds_beyond", -9.0),
            weight=1.0,
        )
    )
    assert given is not None
    assert more_offensive(given, LAKERS, CELTICS) == 1.0
    assert more_offensive(given, CELTICS, NUGGETS) == -1.0


def test_a_chance_is_moved_in_log_odds() -> None:
    moved = to_the_offense(0.3, 0.15)
    assert math.log(moved / (1 - moved)) == pytest.approx(math.log(0.3 / 0.7) + 0.15)
    assert to_the_offense(0.3, 0.0) == pytest.approx(0.3)
    assert to_the_offense(0.0, 0.5) == 0.0 and to_the_offense(1.0, -0.5) == 1.0


def test_a_context_without_the_feature_has_nothing_to_add() -> None:
    assert crashing(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)) is None
    # Before the league has rebounded a miss only the weight is given.
    only_the_weight = (make_value("E3", "weight", number=1.0), make_value("E3", "league_rebounds_beyond"))
    assert crashing(context_of(GAME, eastern(GAME.game_date, 17), only_the_weight, stage=2)) is None


def test_the_rebound_draws_move_the_offenses_six_together_and_the_defenses_to_the_rest() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, _, _ = some_chances()
    alone = laid_out.rebound(laid, offense, defense)
    theirs = [0, 1, 2, 3, 4, 10]
    more = np.linspace(-0.4, 0.4, len(offense))
    moved = laid_out.rebound(laid, offense, defense, more)
    assert moved.sum(axis=1) == pytest.approx(np.ones(len(offense)))
    before, after = alone[:, theirs].sum(axis=1), moved[:, theirs].sum(axis=1)
    assert np.log(after / (1 - after)) == pytest.approx(np.log(before / (1 - before)) + more)
    # Within a side, who gets it is as it was.
    assert moved[:, theirs] / after[:, None] == pytest.approx(alone[:, theirs] / before[:, None])
    assert moved[:, 5:10] / (1 - after)[:, None] == pytest.approx(alone[:, 5:10] / (1 - before)[:, None])
    # One number moves every miss by it, and nothing leaves each draw as it was.
    by_one = laid_out.rebound(laid, offense, defense, 0.25)[:, theirs].sum(axis=1)
    assert np.log(by_one / (1 - by_one)) == pytest.approx(np.log(before / (1 - before)) + 0.25)
    assert laid_out.rebound(laid, offense, defense, 0.0) == pytest.approx(alone)
    # The draw for one miss says the same.
    five = [ORDER[place] for place in offense[0]]
    against_five = [ORDER[place] for place in defense[0]]
    one = shares.rebound(given, five, against_five, float(more[0]))
    assert sum(one.values()) == pytest.approx(1.0)
    for place, player_id in enumerate(five):
        assert one[OFFENSIVE, player_id] == pytest.approx(moved[0, place])
    for place, player_id in enumerate(against_five):
        assert one[DEFENSIVE, player_id] == pytest.approx(moved[0, 5 + place])
    assert one[OFFENSIVE, None] == pytest.approx(moved[0, 10])
    assert one[DEFENSIVE, None] == pytest.approx(moved[0, 11])
    assert shares.rebound(given, five, against_five) == shares.rebound(given, five, against_five, 0.0)
