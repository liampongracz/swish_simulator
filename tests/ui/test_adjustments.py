"""Why a projection moved, in words."""

from typing import Any

from swish.simulator import adjustments as written
from swish.ui import adjustments, sim_charts
from tests.ui.game_day import IN_DOUBT, NAMES, OUT, STAR, VISITING_STAR, why_it_moved
from tests.ui.helpers import CELTICS, KNICKS

TEAMS = {CELTICS: "BOS", KNICKS: "NYK"}


def test_every_step_the_simulator_writes_has_a_name() -> None:
    """The UI reads the file and may not import what writes it, so it has the names again."""
    assert tuple(adjustments.MINUTES) == written.MINUTES_STEPS
    assert tuple(adjustments.SCORING) == written.SCORING_STEPS
    assert tuple(adjustments.PACE) == written.PACE_STEPS
    assert sim_charts.ADJUSTMENTS_VERSION == written.VERSION


def test_a_players_minutes_go_from_his_usual_to_the_simulated_average() -> None:
    assert adjustments.minutes_rows(why_it_moved(), STAR, NAMES) == [
        ("Usual minutes, with everyone available", "34.1"),
        (f"Teammates who may sit ({NAMES[IN_DOUBT]} +2.1, {NAMES[105]} +0.5)", "+2.6"),
        ("Your cap or target", "-4.0"),
        ("Sharing out the team's minutes", "-0.6"),
        ("The team's own rotations", "+1.9"),
        ("Held toward the baseline", "-0.9"),
        ("Fouls, blowouts and overtime as simulated", "+0.1"),
        ("Simulated average", "33.2"),
    ]
    # One the baseline has no line for starts from the rotation.
    assert adjustments.minutes_rows(why_it_moved(), VISITING_STAR, NAMES)[0] == (
        "The team's own rotations", "35.4",
    )  # fmt: skip
    assert adjustments.minutes_rows(why_it_moved(), OUT, NAMES) == []


def test_a_player_only_an_override_puts_in_the_game_starts_from_nothing() -> None:
    """His target reads as what it adds, so the nothing it is added to has to be above it."""
    found = why_it_moved()
    [his] = [one for one in found["players"] if one["player_id"] == STAR]
    his |= {
        "simulated": 13.8,
        "minutes": [
            {"step": "usual", "by": 0.0}, {"step": "teammates", "by": 0.0}, {"step": "share", "by": 0.0},
            {"step": "override", "by": 14.0}, {"step": "played", "by": -0.2},
        ],
        "teammates": [],
    }  # fmt: skip
    assert adjustments.minutes_rows(found, STAR, NAMES) == [
        ("Usual minutes, with everyone available", "0.0"),
        ("Your cap or target", "+14.0"),
        ("Fouls, blowouts and overtime as simulated", "-0.2"),
        ("Simulated average", "13.8"),
    ]


def test_a_teams_scoring_and_the_pace_go_to_where_the_run_landed() -> None:
    assert adjustments.scoring_rows(why_it_moved(), KNICKS, TEAMS) == [
        ("NYK offense", "117.3"),
        ("BOS defense", "-2.6"),
        ("Who plays for NYK", "-0.7"),
        ("Home court", "+1.2"),
        ("Team ratings", "115.2"),
        ("Simulated, before reconciling", "112.9"),
        ("Reconciled to (times 1.011)", "114.1"),
        ("Simulated average", "114.0"),
    ]
    assert adjustments.pace_rows(why_it_moved(), "NYK", "BOS") == [
        ("The league's pace", "99.4"),
        ("NYK pace", "-1.8"),
        ("BOS pace", "-2.1"),
        ("Chance of overtime", "+0.9"),
        ("Team ratings (times 0.970)", "96.4"),
        ("Simulated, before reconciling", "97.3"),
        ("Reconciled to (times 0.995)", "96.8"),
        ("Simulated average", "96.9"),
    ]


def test_a_run_with_no_ratings_or_no_reconciliation_shows_what_it_has() -> None:
    bare: dict[str, Any] = why_it_moved() | {"scoring": [], "pace": None, "fouls": None, "overrides": []}
    assert adjustments.scoring_rows(bare, KNICKS, TEAMS) == []
    assert adjustments.scoring_rows(why_it_moved(), None, TEAMS) == []
    assert adjustments.pace_rows(bare, "NYK", "BOS") == [] and adjustments.also_said(bare, NAMES) == []
    free = why_it_moved()
    del free["pace"]["held"]
    assert adjustments.pace_rows(free, "NYK", "BOS")[-1] == ("Team ratings (times 0.970)", "96.4")


def test_the_referees_and_the_overrides_are_said_beside_them() -> None:
    assert adjustments.also_said(why_it_moved(), NAMES) == [
        "Tonight's referees multiply the odds of a shooting foul by 1.04 and of another foul by 0.99.",
        "Your overrides in this run: Jalen Brunson at most 24 min.",
    ]
