"""How long a chance takes and how often it is in transition, from the two teams' tendencies."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.models.tempo import first_chance_seconds, length_scale, length_scales, of_the_league, runs, tempo
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME

LEAGUE = (
    make_value("E1", "league_seconds", number=14.0),
    make_value("E2", "league_transition_share", number=0.4),
)


def team(team_id: int, feature_id: str, name: str, number: float) -> Value:
    return make_value(feature_id, name, team_id, None, number)


def context(*held: Value) -> Context:
    return context_of(GAME, eastern(GAME.game_date, 17), (*LEAGUE, *held), stage=2)


def test_a_chance_takes_the_leagues_seconds_and_what_each_team_adds_to_them() -> None:
    given = tempo(
        context(
            team(LAKERS, "E1", "offense_seconds", 13.0),
            team(LAKERS, "E1", "defense_seconds", 14.6),
            team(NUGGETS, "E1", "offense_seconds", 14.5),
            team(NUGGETS, "E1", "defense_seconds", 13.6),
        )
    )
    assert given is not None
    # The Lakers are a second faster than the league and Denver's opponents 0.4 faster.
    assert first_chance_seconds(given, LAKERS, NUGGETS) == pytest.approx(12.6)
    assert first_chance_seconds(given, NUGGETS, LAKERS) == pytest.approx(15.1)
    assert length_scale(given, LAKERS, NUGGETS) == pytest.approx(12.6 / 14.0)
    # A team the context says nothing of is at the league's, on either side.
    assert first_chance_seconds(given, LAKERS, CELTICS) == pytest.approx(13.0)
    assert first_chance_seconds(given, CELTICS, CELTICS) == pytest.approx(14.0)
    league = of_the_league(given)
    assert (
        first_chance_seconds(league, LAKERS, NUGGETS) == 14.0 and length_scale(league, LAKERS, NUGGETS) == 1.0
    )


def test_no_pair_of_teams_is_taken_to_be_out_of_all_measure() -> None:
    given = tempo(
        context(team(LAKERS, "E1", "offense_seconds", 2.0), team(NUGGETS, "E1", "defense_seconds", 30.0))
    )
    assert given is not None
    assert length_scale(given, LAKERS, CELTICS) == pytest.approx(0.5)
    assert length_scale(given, CELTICS, NUGGETS) == pytest.approx(1.5)


def test_the_scale_of_many_chances_at_once_is_each_ones_scale() -> None:
    given = tempo(
        context(team(LAKERS, "E1", "offense_seconds", 13.0), team(NUGGETS, "E1", "defense_seconds", 13.6))
    )
    assert given is not None
    more = np.array([-20.0, -1.5, 0.0, 0.7, 2.0, 30.0])
    each = [length_scale(given, LAKERS, NUGGETS, float(one)) for one in more]
    assert length_scales(given, LAKERS, NUGGETS, more) == pytest.approx(each)


def test_a_possession_won_in_play_runs_by_the_leagues_share_and_each_teams_effect() -> None:
    given = tempo(
        context(
            team(LAKERS, "E2", "offense_transition_share", 0.5),
            team(NUGGETS, "E2", "defense_transition_share", 0.35),
            team(NUGGETS, "E2", "offense_transition_share", 0.99),
            team(LAKERS, "E2", "defense_transition_share", 0.99),
        )
    )
    assert given is not None
    assert runs(given, LAKERS, NUGGETS) == pytest.approx(0.4 + 0.1 - 0.05)
    assert runs(given, LAKERS, CELTICS) == pytest.approx(0.5)
    assert runs(of_the_league(given), LAKERS, NUGGETS) == pytest.approx(0.4)
    # Two effects that add to more than every possession leave a sliver for one that doesn't run.
    assert runs(given, NUGGETS, LAKERS) == pytest.approx(0.99)


def test_a_context_without_the_leagues_numbers_has_no_tempo() -> None:
    assert tempo(context()) is not None
    for without in range(len(LEAGUE)):
        held = LEAGUE[:without] + LEAGUE[without + 1 :]
        assert tempo(context_of(GAME, eastern(GAME.game_date, 17), held, stage=2)) is None
