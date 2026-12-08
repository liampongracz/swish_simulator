"""What each team comes into the game with, and how far it moves the team's rating: checked by hand."""

from dataclasses import replace

import pytest

from swish.features import Value
from swish.models import Shift, condition_shifts, team_scores
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import ANCHORS, GAME, context

# The second night of a back-to-back takes 2 points from what a team scores for each 100 possessions
# and adds 1 to what it allows. One night in ten is one for a team at home, and one in five away.
REST = (
    Value("G1", "scored_on_back_to_back", number=-2.0),
    Value("G1", "allowed_on_back_to_back", number=1.0),
    Value("G1", "usual_is_back_to_back_at_home", number=0.1),
    Value("G1", "usual_is_back_to_back_away", number=0.2),
)
# A thousand miles takes half a point from what a team scores and adds a quarter to what it allows.
# A team at home has usually come 200 miles and a visitor 600.
TRAVEL = (
    Value("G2", "scored_per_thousand_miles", number=-0.5),
    Value("G2", "allowed_per_thousand_miles", number=0.25),
    Value("G2", "usual_thousand_miles_at_home", number=0.2),
    Value("G2", "usual_thousand_miles_away", number=0.6),
)
# The Lakers played last night and have come 1,600 miles. Denver, at home, did neither.
TONIGHT = (
    Value("G1", "is_back_to_back", team_id=LAKERS, number=1.0),
    Value("G1", "is_back_to_back", team_id=NUGGETS, number=0.0),
    Value("G2", "thousand_miles", team_id=LAKERS, number=1.6),
    Value("G2", "thousand_miles", team_id=NUGGETS, number=0.0),
)


def test_a_condition_moves_a_team_by_its_effect_times_how_far_tonight_is_from_usual() -> None:
    shifts = condition_shifts(context(*REST, *TONIGHT))
    # The Lakers are 1 - 0.2 = 0.8 of a back-to-back above a visitor's usual, and Denver 0.1 below a
    # home team's. A rested team is a little above its rating, which is over all its nights.
    assert shifts == {
        NUGGETS: Shift(round(0.2, 6), round(-0.1, 6)),
        LAKERS: Shift(round(-1.6, 6), round(0.8, 6)),
    }


def test_a_teams_conditions_add_up() -> None:
    shifts = condition_shifts(context(*REST, *TRAVEL, *TONIGHT))
    # The Lakers are 1.6 - 0.6 = 1 thousand miles above usual, and Denver 0.2 below.
    assert shifts == {
        NUGGETS: Shift(round(0.2 + 0.1, 6), round(-0.1 - 0.05, 6)),
        LAKERS: Shift(round(-1.6 - 0.5, 6), round(0.8 + 0.25, 6)),
    }


def test_a_condition_with_no_effect_moves_nothing() -> None:
    # The registry has the effects of travel off, so there is how far each team came and no more.
    assert condition_shifts(context(*REST, *TONIGHT)) == condition_shifts(
        context(*REST, *TONIGHT, Value("G2", "scored_per_thousand_miles", number=-0.5))
    )
    assert condition_shifts(context(*TONIGHT)) == {}
    assert condition_shifts(context()) == {}


def test_a_team_at_a_neutral_site_is_away() -> None:
    neutral = replace(context(*REST, *TONIGHT), game=replace(GAME, is_neutral_site=True))
    assert condition_shifts(neutral) == {
        NUGGETS: Shift(round(0.4, 6), round(-0.2, 6)),
        LAKERS: Shift(round(-1.6, 6), round(0.8, 6)),
    }


def test_a_team_with_no_game_before_this_one_has_none_of_a_condition() -> None:
    # Denver's first game of the season: whether it played last night is missing, and it didn't.
    first = tuple(replace(value, number=None) if value.team_id == NUGGETS else value for value in TONIGHT[:2])
    assert condition_shifts(context(*REST, *first)) == condition_shifts(context(*REST, *TONIGHT[:2]))
    assert condition_shifts(context(*REST, TONIGHT[0])) == condition_shifts(context(*REST, *TONIGHT[:2]))


def test_the_baseline_moves_each_teams_rating_by_what_it_comes_with() -> None:
    scores = team_scores(context(*ANCHORS, *REST, *TONIGHT))
    # As in the anchors' own test, the pace is 99. Denver scores 114 + 0.2 for itself, against the
    # 113 + 0.8 the Lakers allow: 119 + 1 for each 100 possessions. The Lakers score 108 - 1.6
    # against the 109 - 0.1 Denver allows: 105 - 1.7.
    assert scores is not None
    assert scores.home == pytest.approx(0.99 * 120) and scores.away == pytest.approx(0.99 * 103.3)
    assert scores.possessions == 99.0
