"""How the margin and the time left move a team's makes: the game state (H1, H2) in the possession
model."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.features.game_state import BANDS, per_point_name
from swish.models.game_state import game_state, garbage_time, more_makes
from tests.features.helpers import context_of, eastern
from tests.models.test_baseline import GAME

# Points for each 100 possessions for each point of margin, by band, and what moving every attempt's
# log odds by 1 adds to a possession.
SLOPES = (-0.1, -0.2, -0.3, -0.5)
CONVERSION = 0.5


def context(*held: Value, weight: float = 1.0, slopes: tuple[float | None, ...] = SLOPES) -> Context:
    numbers = [
        make_value("H1", "weight", number=weight),
        make_value("H1", "margin_cap", number=20),
        make_value("H1", "points_per_log_odds", number=CONVERSION),
    ]
    numbers += [
        make_value("H1", per_point_name(band), number=slope)
        for (band, _), slope in zip(BANDS, slopes, strict=True)
        if slope is not None
    ]
    return context_of(GAME, eastern(GAME.game_date, 17), (*numbers, *held), stage=2)


def test_a_lead_takes_from_the_makes_of_the_team_with_it_by_the_band_of_the_clock() -> None:
    given = game_state(context())
    assert given is not None
    margins = np.array([10, -10, 0, 10, 10, 10])
    seconds = np.array([0.0, 600.0, 2000.0, 1500.0, 2200.0, 2700.0])
    # A slope of -0.1 points for each 100 possessions for each point is -0.002 in log odds at 0.5
    # points for each 1 of them.
    assert more_makes(given, margins, seconds) == pytest.approx([-0.02, 0.02, 0.0, -0.04, -0.06, -0.1])
    # Overtime is in the last band, and a margin past the cap counts as the cap.
    assert more_makes(given, np.array([30, -45]), 3000.0) == pytest.approx([-0.2, 0.2])


def test_the_weight_scales_it_and_a_band_with_no_slope_moves_nothing() -> None:
    half = game_state(context(weight=0.5))
    assert half is not None
    assert more_makes(half, np.array([10]), 0.0) == pytest.approx([-0.01])
    missing = game_state(context(slopes=(None, -0.2, -0.3, -0.5)))
    assert missing is not None
    assert more_makes(missing, np.array([10, 10]), np.array([0.0, 1500.0])) == pytest.approx([0.0, -0.04])


def test_a_context_with_nothing_to_move_a_make_by_gives_none() -> None:
    assert game_state(context(weight=0.0)) is None
    assert game_state(context(slopes=(None, None, None, None))) is None
    assert game_state(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)) is None


def test_garbage_time_moves_every_make_by_its_points_over_the_conversion() -> None:
    held = (
        make_value("H1", "garbage_time_points", number=-5.0, sample=50.0),
        make_value("H1", "garbage_time_pace", number=0.95, sample=50.0),
    )
    given = garbage_time(context(*held))
    assert given is not None
    # 5 points fewer for each 100 possessions is 0.05 a possession, 0.1 in log odds at 0.5 points
    # for each 1 of them.
    assert given.makes == pytest.approx(-0.1)
    assert given.pace == pytest.approx(0.95)
    # The game state's weight doesn't size it: its own switch does.
    weightless = garbage_time(context(*held, weight=0.0))
    assert weightless is not None and weightless.makes == pytest.approx(-0.1)


def test_a_context_without_garbage_time_gives_none() -> None:
    assert garbage_time(context()) is None
    only_points = make_value("H1", "garbage_time_points", number=-5.0, sample=50.0)
    assert garbage_time(context(only_points)) is None
