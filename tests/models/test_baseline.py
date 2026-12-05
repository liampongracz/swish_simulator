"""The baseline's team scores: a game's two scores from the team anchors, checked by hand."""

from dataclasses import replace
from datetime import date

from swish.features import Context, Game, Value
from swish.models import TeamScores, team_scores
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


def context(*values: Value) -> Context:
    return Context(GAME, eastern(date(2026, 1, 20), 17), "fs_test", 1, values)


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


def test_a_games_scores_come_from_pace_the_two_ratings_and_home_court() -> None:
    scores = team_scores(context(*ANCHORS))
    # A pace of 102 + 97 - 100 = 99 over 48 minutes. Denver scores 114 + 113 - 110 + 2 = 119 for each
    # 100 possessions, and the Lakers 108 + 109 - 110 - 2 = 105.
    assert scores is not None
    assert scores == TeamScores(home=0.99 * 119, away=0.99 * 105, possessions=99.0)
    assert scores.margin == 0.99 * 119 - 0.99 * 105 and scores.total == 0.99 * 224


def test_the_expected_overtime_lengthens_the_game_and_leaves_the_rates_alone() -> None:
    longer = tuple(
        replace(value, number=48.5) if value.name == "game_minutes" else value for value in ANCHORS
    )
    scores = team_scores(context(*longer))
    assert scores is not None and scores.possessions == 99 * 48.5 / 48
    assert scores.home / scores.possessions == 1.19 and scores.away / scores.possessions == 1.05


def test_the_home_edge_moves_the_margin_and_not_the_total() -> None:
    with_edge = team_scores(context(*ANCHORS))
    neutral = team_scores(
        context(*(replace(value, number=0.0) if value.feature == "G4" else value for value in ANCHORS))
    )
    assert with_edge is not None and neutral is not None
    assert with_edge.total == neutral.total
    # Four points for each 100 possessions, on 99 possessions.
    assert round(with_edge.margin - neutral.margin, 9) == 3.96


def test_a_context_that_lacks_an_anchor_gives_no_scores() -> None:
    for gone in range(len(ANCHORS)):
        assert team_scores(context(*ANCHORS[:gone], *ANCHORS[gone + 1 :])) is None
    # A value that is there and missing is no number either.
    missing = tuple(
        replace(value, number=None) if value.name == "league_per_100" else value for value in ANCHORS
    )
    assert team_scores(context(*missing)) is None
