"""The roster adjustment: how far a team's rating moves for who is expected to play, checked by hand."""

from datetime import date

import pytest

from swish.features import Context, Game, Value
from swish.models import Shift, TeamScores, expected_minutes, roster_shifts, roster_weight, team_scores
from tests.features.helpers import LAKERS, NUGGETS, eastern

GAME = Game(
    "0022500615",
    2025,
    "regular",
    date(2026, 1, 20),
    eastern(date(2026, 1, 20), 21),
    NUGGETS,
    LAKERS,
    1,
    False,
)
# Six Lakers, each with what he adds to the points his team scores and allows for each 100
# possessions. The first is the star.
IMPACT = {11: (5.0, -1.0), 12: (1.0, 0.0), 13: (0.0, 1.0), 14: (0.0, 0.0), 15: (-1.0, 0.0), 16: (-2.0, 1.0)}
# The lineups the Lakers' rating was earned with were worth 3 on offense and nothing on defense.
USUAL = (3.0, 0.0)
# Denver, at home, scores 114 and allows 109 for each 100 possessions and plays at 102. The Lakers
# score 108, allow 113 and play at 97. The league scores 110 at a pace of 100.
ANCHORS = (
    Value("G4", "home_per_100", number=4.0),
    Value("I1", "league_per_100", number=110.0),
    Value("I1", "offense_per_100", team_id=NUGGETS, number=114.0),
    Value("I1", "defense_per_100", team_id=NUGGETS, number=109.0),
    Value("I1", "offense_per_100", team_id=LAKERS, number=108.0),
    Value("I1", "defense_per_100", team_id=LAKERS, number=113.0),
    Value("I2", "league_pace_per_48", number=100.0),
    Value("I2", "game_minutes", number=48.0),
    Value("I2", "pace_per_48", team_id=NUGGETS, number=102.0),
    Value("I2", "pace_per_48", team_id=LAKERS, number=97.0),
)


def roster(weight: float | None = 1.0, usual: tuple[float, float] | None = USUAL) -> tuple[Value, ...]:
    """The feature builder's part: each Laker's impact, the Lakers' usual lineup and the weight."""
    values = []
    for player, (offense, defense) in IMPACT.items():
        values.append(Value("I3", "offense_per_100", team_id=LAKERS, player_id=player, number=offense))
        values.append(Value("I3", "defense_per_100", team_id=LAKERS, player_id=player, number=defense))
    if usual is not None:
        values.append(Value("I4", "usual_offense_per_100", team_id=LAKERS, number=usual[0]))
        values.append(Value("I4", "usual_defense_per_100", team_id=LAKERS, number=usual[1]))
    if weight is not None:
        values.append(Value("I4", "weight", number=weight))
    return tuple(values)


def context(*values: Value) -> Context:
    return Context(GAME, eastern(date(2026, 1, 20), 17), "fs_test", 1, values)


# The five who play when the star sits, 48 minutes each.
WITHOUT_HIM = {LAKERS: {11: 0.0, 12: 48.0, 13: 48.0, 14: 48.0, 15: 48.0, 16: 48.0}}


def test_a_teams_shift_is_tonights_lineup_less_the_usual_one() -> None:
    # Without the star the five on the floor add 1 + 0 + 0 - 1 - 2 = -2 on offense and 2 on defense.
    assert roster_shifts(context(*roster()), WITHOUT_HIM) == {LAKERS: Shift(-2.0 - 3.0, 2.0 - 0.0)}
    # With everyone at 40 minutes it is five sixths of the six: 2.5 on offense and 5 / 6 on defense.
    evenly = {LAKERS: dict.fromkeys(IMPACT, 40.0)}
    [shift] = roster_shifts(context(*roster()), evenly).values()
    assert shift.offense == pytest.approx(2.5 - 3.0) and shift.defense == pytest.approx(5 / 6)


def test_the_weight_scales_the_shift_and_none_means_no_shift() -> None:
    assert roster_weight(context(*roster(0.5))) == 0.5
    assert roster_shifts(context(*roster(0.5)), WITHOUT_HIM) == {LAKERS: Shift(-2.5, 1.0)}
    for weight in (0.0, None):
        assert roster_weight(context(*roster(weight))) == 0.0
        assert roster_shifts(context(*roster(weight)), WITHOUT_HIM) == {}


def test_a_team_with_no_usual_lineup_or_no_rated_player_has_no_shift() -> None:
    assert roster_shifts(context(*roster(usual=None)), WITHOUT_HIM) == {}
    # Denver has minutes and nobody with an impact.
    denver = {NUGGETS: {21: 48.0, 22: 48.0}}
    assert roster_shifts(context(*roster()), WITHOUT_HIM | denver) == {LAKERS: Shift(-5.0, 2.0)}
    # A player with no impact is left out of the lineup, and the rest are counted as the whole of it.
    with_a_stranger = {LAKERS: WITHOUT_HIM[LAKERS] | {17: 48.0}}
    assert roster_shifts(context(*roster()), with_a_stranger) == {LAKERS: Shift(-5.0, 2.0)}


def minutes(sits: int | None = None) -> tuple[Value, ...]:
    """Six Lakers who each play the whole game when they play, one of them sure to sit."""
    values = [Value("B3", "minutes", team_id=LAKERS, player_id=player, number=48.0) for player in IMPACT]
    if sits is not None:
        values.append(Value("A2", "chance", team_id=LAKERS, player_id=sits, number=0.0))
    return tuple(values)


def test_the_minutes_expected_of_a_player_are_his_minutes_by_his_chance_of_entering() -> None:
    assert expected_minutes(context(*ANCHORS, *minutes(sits=11))) == WITHOUT_HIM
    # With all six sure to play, the 240 minutes are shared among them.
    assert expected_minutes(context(*ANCHORS, *minutes())) == {LAKERS: dict.fromkeys(IMPACT, 40.0)}


def test_a_team_missing_its_star_is_projected_to_score_less_and_allow_more() -> None:
    anchors = team_scores(context(*ANCHORS, *minutes(sits=11)))
    moved = team_scores(context(*ANCHORS, *minutes(sits=11), *roster()))
    # The Lakers' offense goes from 108 to 103 and their defense from 113 to 115. On 99 possessions
    # Denver scores 114 + 115 - 110 + 2 = 121 for each 100, and the Lakers 103 + 109 - 110 - 2 = 100.
    assert anchors == TeamScores(home=0.99 * 119, away=0.99 * 105, possessions=99.0)
    assert moved is not None and moved.possessions == 99.0
    assert moved.home == pytest.approx(0.99 * 121) and moved.away == pytest.approx(0.99 * 100)
    # With him back and the usual lineup tonight's, nothing moves.
    as_usual = team_scores(context(*ANCHORS, *minutes(), *roster(usual=(2.5, 5 / 6))))
    assert as_usual is not None
    assert as_usual.home == pytest.approx(0.99 * 119) and as_usual.away == pytest.approx(0.99 * 105)


def test_without_the_roster_adjustment_the_scores_are_the_anchors_alone() -> None:
    for weight in (0.0, None):
        scores = team_scores(context(*ANCHORS, *minutes(sits=11), *roster(weight)))
        assert scores == TeamScores(home=0.99 * 119, away=0.99 * 105, possessions=99.0)
