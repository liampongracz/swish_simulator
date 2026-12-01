"""End-of-period heaves: the feed's own heave action from 2025-26, and the same shot in the seasons
before it, found by the league's rule of 36 feet or more with 3 seconds or less left."""

import gzip
import json
from typing import Any

import pytest

from swish.parsers import HEAVE_FEET, HEAVE_SECONDS, clock_seconds, is_heave, is_team_heave
from tests.helpers import REPO_ROOT

RAW = REPO_ROOT / "tests" / "fixtures" / "raw"


def actions(name: str) -> list[dict[str, Any]]:
    game = json.loads(gzip.decompress((RAW / f"{name}.json.gz").read_bytes()))["game"]
    found: list[dict[str, Any]] = game["actions"]
    return found


def shot(clock: str, distance: float, result: str = "Missed", kind: str = "3pt") -> dict[str, Any]:
    """A field goal attempt as the live feed logs it, cut down to the fields the rule reads."""
    return {"actionType": kind, "clock": clock, "shotDistance": distance, "shotResult": result, "personId": 1}


# The feed's heave action, whole, from Golden State at the Lakers on 21 October 2025.
TEAM_HEAVE = {
    "actionNumber": 528,
    "clock": "PT00M00.30S",
    "timeActual": "2025-10-22T04:10:51.3Z",
    "period": 3,
    "periodType": "REGULAR",
    "teamId": 1610612747,
    "teamTricode": "LAL",
    "actionType": "heave",
    "qualifiers": [],
    "personId": 0,
    "x": None,
    "y": None,
    "area": "Mid-Range",
    "areaDetail": "16-24 Right Center",
    "side": None,
    "shotDistance": 72.39,
    "possession": 1610612747,
    "scoreHome": "79",
    "scoreAway": "90",
    "edited": "2025-10-22T04:11:34Z",
    "orderNumber": 5270000,
    "isTargetScoreLastPeriod": False,
    "subType": "",
    "xLegacy": None,
    "yLegacy": None,
    "isFieldGoal": 0,
    "description": "LAL Heave",
    "personIdsFilter": [],
}


def test_the_feeds_heave_action_is_a_heave_with_no_player() -> None:
    assert is_team_heave(TEAM_HEAVE)
    assert is_heave(TEAM_HEAVE)
    # What the parser can't rely on: it is not flagged as a field goal, has no result, no player and
    # no location, and its zone label says mid-range for a shot from 72 feet.
    assert TEAM_HEAVE["isFieldGoal"] == 0
    assert "shotResult" not in TEAM_HEAVE
    assert TEAM_HEAVE["personId"] == 0
    assert TEAM_HEAVE["x"] is None


def test_a_marked_heave_is_one_whatever_its_distance() -> None:
    # Boston's on 9 November 2025 was logged from 29 feet, one of 5 in 1,159 from under 36.
    assert is_heave({**TEAM_HEAVE, "shotDistance": 29.17, "clock": "PT00M00.00S"})
    assert is_heave({"actionType": "heave"})


def test_playbyplayv3_writes_the_heave_with_a_capital_and_no_team() -> None:
    marked = [action for action in actions("nba_stats/playbyplayv3_0022500615") if is_team_heave(action)]

    assert [(action["actionType"], action["subType"]) for action in marked] == [
        ("Heave", "Team Field Goal Attempt")
    ]
    assert marked[0]["teamId"] == 0
    assert marked[0]["description"] == "SPURS Heave"


def test_a_saved_game_has_one_heave_and_its_rebound_points_back_to_it() -> None:
    game = sorted(actions("nba_live/playbyplay_0022500100"), key=lambda action: action["orderNumber"])
    heaves = [action for action in game if is_heave(action)]

    assert [(action["description"], action["period"], action["clock"]) for action in heaves] == [
        ("ORL Heave", 2, "PT00M00.30S")
    ]
    after = game[game.index(heaves[0]) + 1]
    assert (after["actionType"], after["subType"], after["personId"]) == ("rebound", "offensive", 0)
    assert after["shotActionNumber"] == heaves[0]["actionNumber"]
    # The two other shots in the last seconds of a period in this game were from 7 and 24 feet.
    late = [a for a in game if a["actionType"] in ("2pt", "3pt") and (clock_seconds(a["clock"]) or 99) <= 3]
    assert [a["shotDistance"] for a in late] == [7.46, 23.78]


def test_before_2025_26_a_heave_is_the_shooters_missed_three_and_the_rule_finds_it() -> None:
    # A. Black's miss from 42 feet with 0.1 seconds left, 9 November 2025, which the feed left with
    # the shooter: in the seasons before 2025-26 every heave looks like this.
    missed = shot("PT00M00.10S", 42.58)

    assert is_heave(missed)
    assert not is_team_heave(missed)


def test_a_made_heave_is_a_heave_and_stays_the_shooters_basket() -> None:
    # J. Murray from 55 feet with a second left, 25 October 2025. The feed logs it as his three.
    made = shot("PT00M01.00S", 55.68, result="Made")

    assert is_heave(made)
    assert not is_team_heave(made)


@pytest.mark.parametrize(
    ("clock", "distance", "expected"),
    [
        ("PT00M03.00S", HEAVE_FEET, True),
        ("PT00M00.00S", 36.0, True),
        ("PT00M01.00S", 34.32, False),  # M. Monk, 26 October 2025: late, and a long three
        ("PT00M01.50S", 35.99, False),
        ("PT00M03.10S", 58.83, False),  # L. James, 9 May 2026: long, and a tenth too early
        ("PT11M58.00S", 60.0, False),
        ("PT01M02.00S", 40.0, False),
    ],
)
def test_the_rule_is_36_feet_or_more_with_3_seconds_or_less_left(
    clock: str, distance: float, expected: bool
) -> None:
    assert HEAVE_SECONDS == 3.0
    assert is_heave(shot(clock, distance)) is expected


def test_only_field_goal_attempts_can_be_heaves() -> None:
    for kind in ("freethrow", "rebound", "block", "turnover", "period"):
        assert not is_heave(shot("PT00M00.50S", 60.0, kind=kind))


def test_a_shot_with_no_clock_or_no_distance_is_not_guessed_at() -> None:
    assert not is_heave({"actionType": "3pt", "shotDistance": 60.0})
    assert not is_heave({"actionType": "3pt", "clock": "PT00M00.50S"})
    assert not is_heave({"actionType": "3pt", "clock": "0:00.5", "shotDistance": 60.0})
    assert not is_heave({"actionType": "3pt", "clock": "PT00M00.50S", "shotDistance": "60"})
    assert not is_heave({})


def test_the_clock_is_read_as_seconds_left_in_the_period() -> None:
    assert clock_seconds("PT00M00.30S") == 0.3
    assert clock_seconds("PT12M00.00S") == 720.0
    assert clock_seconds("PT02M05S") == 125.0
    assert clock_seconds("") is None
    assert clock_seconds(None) is None
    assert clock_seconds("12:00") is None
