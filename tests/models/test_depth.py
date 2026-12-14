"""Tonight's minutes for the kind of game and what the season has at stake (step 2.1e)."""

from dataclasses import replace

import pytest

from swish.features import Value
from swish.models.depth import power_of, reshaped
from swish.models.rotation import tonight
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import context
from tests.models.test_rotation import EIGHT, held

TIGHT = (Value("B11", "tight_power", number=1.4), Value("B11", "tight_half_life", number=5.0))
EASE = (Value("G6", "ease_power", number=0.85), Value("G6", "ease_behind", number=0.3))


def kind(playoffs: bool = False, play_in: bool = False, games: float = 0.0) -> tuple[Value, ...]:
    return (
        Value("G7", "playoffs", number=float(playoffs)),
        Value("G7", "play_in", number=float(play_in)),
        Value("G7", "cup", number=0.0),
        Value("G7", "postseason_games", team_id=LAKERS, number=games),
        Value("G7", "postseason_games", team_id=NUGGETS, number=0.0),
    )


def phase(out: float = 0.0, settled: float = 0.0, behind: float = 0.0) -> tuple[Value, ...]:
    return (
        Value("G6", "out", team_id=LAKERS, number=out),
        Value("G6", "settled", team_id=LAKERS, number=settled),
        Value("G6", "behind", team_id=LAKERS, number=behind),
    )


def test_a_postseason_game_tightens_most_in_a_teams_first_and_less_with_each_after() -> None:
    assert power_of(context(*TIGHT, *EASE, *kind(playoffs=True)), LAKERS) == pytest.approx(1.4)
    assert power_of(context(*TIGHT, *EASE, *kind(play_in=True)), LAKERS) == pytest.approx(1.4)
    # Five of its postseason games halve what the power adds, and ten quarter it.
    assert power_of(context(*TIGHT, *kind(playoffs=True, games=5.0)), LAKERS) == pytest.approx(1.2)
    assert power_of(context(*TIGHT, *kind(playoffs=True, games=10.0)), LAKERS) == pytest.approx(1.1)
    # A team out of contention in the regular season is no reason to tighten in the postseason.
    assert power_of(context(*TIGHT, *EASE, *kind(playoffs=True), *phase(out=1.0)), LAKERS) == pytest.approx(
        1.4
    )


def test_a_team_with_nothing_left_to_play_for_eases_and_the_rest_play_as_stage_1_has_them() -> None:
    for flags in (phase(out=1.0), phase(settled=1.0), phase(behind=0.3), phase(behind=2.0)):
        assert power_of(context(*TIGHT, *EASE, *kind(), *flags), LAKERS) == 0.85
    assert power_of(context(*TIGHT, *EASE, *kind(), *phase(behind=0.29)), LAKERS) == 1.0
    # A team the phase says nothing of, and a context without the features, are left alone.
    assert power_of(context(*TIGHT, *EASE, *kind(), *phase(out=1.0)), NUGGETS) == 1.0
    assert power_of(context(), LAKERS) == 1.0


def test_minutes_raised_to_a_power_keep_the_teams_expected_total() -> None:
    minutes = {1: 36.0, 2: 30.0, 3: 24.0, 4: 12.0, 5: 0.0}
    chances = {1: 1.0, 2: 1.0, 3: 1.0, 4: 0.5, 5: 0.0}
    assert reshaped(minutes, chances, 1.0) == minutes
    tight = reshaped(minutes, chances, 1.4)
    eased = reshaped(minutes, chances, 0.85)
    for moved in (tight, eased):
        assert sum(moved[player] * chances[player] for player in minutes) == pytest.approx(96.0)
        assert moved[5] == 0.0
    # Above 1 the most-played gain and the least-played lose, and below 1 the other way.
    assert tight[1] > minutes[1] and tight[4] < minutes[4]
    assert eased[1] < minutes[1] and eased[4] > minutes[4]
    # The order of the players is kept, and so is each ratio's direction: a power of the ratio.
    assert tight[1] / tight[2] == pytest.approx((36.0 / 30.0) ** 1.4)


def test_tonights_minutes_for_the_templates_are_moved_by_the_kind_of_game() -> None:
    usual = {1: 36.0, 2: 36.0, 3: 34.0, 4: 32.0, 5: 30.0, 6: 26.0, 7: 24.0, 8: 22.0}
    plain = tonight(held(minutes=usual), LAKERS, dict.fromkeys(EIGHT, True))
    game = held(minutes=usual)
    postseason = replace(game, values=(*game.values, *TIGHT, *kind(playoffs=True)))
    playoff = tonight(postseason, LAKERS, dict.fromkeys(EIGHT, True))
    assert plain.minutes == usual
    assert playoff.starters == plain.starters
    assert sum(playoff.minutes.values()) == pytest.approx(sum(usual.values()))
    assert playoff.minutes[1] > usual[1] and playoff.minutes[8] < usual[8]
