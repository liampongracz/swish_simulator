"""Scoring the team's foul tendency, on a game planted by hand."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.team_fouls import (
    FEATURES,
    OTHER,
    OTHER_BANDS,
    SHOOTING,
    SHOOTING_BANDS,
    count_loss,
    team_fouls_registry,
    walk_team_fouls,
    walk_team_fouls_each,
)
from swish.backtest.tendencies import _loss, band_of
from swish.backtest.tune import settings_to_try
from swish.common import FeaturesSettings, Paths
from swish.db import transaction, visit
from swish.features import Context, build_context
from swish.models import against
from swish.models.draws import offense
from swish.models.other_fouls import foul_chance, other_fouls_of
from swish.models.team_fouls import more_other_fouls, more_shooting_fouls, team_fouls
from tests.backtest.test_baseline import run
from tests.backtest.test_defense import plant
from tests.features.helpers import LAKERS, NUGGETS, add_foul, database, eastern, repo_registry
from tests.features.test_offense import AUSTIN, LAKERS_FIVE, LEBRON, NIKOLA, NUGGETS_FIVE

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The tries of the 20th: who took each, what it was worth and whether it drew a shooting foul.
TRIES = (
    (LEBRON, 2, True),
    (NIKOLA, 2, True),
    (AUSTIN, 3, False),
    (NIKOLA, 2, False),
    (LEBRON, 2, False),
    (LEBRON, 2, False),
)
# Each team's chances on the 20th and the fouls not on a shot it drew.
CHANCES = {LAKERS: (7, 2), NUGGETS: (3, 1)}


def planted(paths: Paths, season: int = 2025) -> None:
    """The games the five on defense are scored on, with fouls that aren't on a shot in both and
    each team's possessions counted, as a loaded game's are.

    On the 8th Nikola is charged with three while the Lakers have the ball and LeBron with one
    while Denver does. On the 20th Nikola is charged with two and Austin with one.
    """
    plant(paths, season)
    before, tonight = f"002{season % 100}00540", f"002{season % 100}00615"
    for number in (1, 2, 3):
        add_foul(paths, before, number, NUGGETS, NIKOLA, 30.0 * number, possession=1, stint=1)
    add_foul(paths, before, 4, LAKERS, LEBRON, 120.0, possession=25, stint=1)
    for number in (1, 2):
        add_foul(paths, tonight, number, NUGGETS, NIKOLA, 30.0 * number, possession=1, stint=1)
    add_foul(paths, tonight, 3, LAKERS, AUSTIN, 90.0, possession=4, stint=1)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.team_games SET possessions = 100")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    return paths


def weighed() -> FeaturesSettings:
    """The repository's registry with all of a team's effect used. Its own weight is 0 since
    2024-25."""
    features = repo_registry()
    entry = features.features["E5"]
    changed = entry.model_copy(update={"tuned": entry.tuned | {"weight": 1.0}})
    return features.model_copy(update={"features": features.features | {"E5": changed}})


def tonight(paths: Paths) -> Context:
    registry = team_fouls_registry(weighed())
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def test_only_what_the_fouls_read_is_built() -> None:
    registry = team_fouls_registry(repo_registry())
    built = {declared.feature_id for declared in registry.at_stage(2)}
    assert built == set(FEATURES) == {"C1", "C2", "C3", "C5", "C7", "C8", "C6", "D4", "D7", "E5"}


def test_each_try_and_each_teams_game_is_scored_with_the_team_in_and_without(paths: Paths) -> None:
    registry = team_fouls_registry(weighed())
    with visit(paths) as db:
        scored = walk_team_fouls(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_team_fouls(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_chances) == (1, 1, 0, 0)
    context = tonight(paths)
    teams, rates, defended = team_fouls(context), offense(context), against.defense(context)
    assert teams is not None and rates is not None and defended is not None
    # The 8th left each defense a number of its own for each kind of foul.
    assert more_shooting_fouls(teams, LAKERS) != 0 and more_other_fouls(teams, NUGGETS) != 0

    # Whether each try drew a shooting foul.
    with_the_team = alone = 0.0
    for player_id, value, was_fouled in TRIES:
        defending, five = (NUGGETS, NUGGETS_FIVE) if player_id in LAKERS_FIVE else (LAKERS, LAKERS_FIVE)
        plain = against.fouled_on(rates, defended, player_id, value, sorted(five))
        moved = against.fouled_on(
            rates, defended, player_id, value, sorted(five), more_shooting_fouls(teams, defending)
        )
        alone += _loss(plain, was_fouled, 1)
        with_the_team += _loss(moved, was_fouled, 1)
    shooting = scored.draws[SHOOTING]
    assert shooting.rows[DAY] == 6
    assert shooting.players[DAY] == pytest.approx(with_the_team)
    assert shooting.league[DAY] == pytest.approx(alone)
    assert sum(band.rows for band in scored.by[SHOOTING].values()) == 6
    assert sum(band.happened for band in scored.by[SHOOTING].values()) == 2

    # The fouls not on a shot each team drew.
    given = other_fouls_of(context, sorted((*LAKERS_FIVE, *NUGGETS_FIVE)))
    assert given is not None
    place_of = {player_id: place for place, player_id in enumerate(given.player_ids)}
    with_the_team = alone = 0.0
    expected = {}
    for team_id, (chances, drawn) in CHANCES.items():
        mine, theirs, defending = (
            (LAKERS_FIVE, NUGGETS_FIVE, NUGGETS) if team_id == LAKERS else (NUGGETS_FIVE, LAKERS_FIVE, LAKERS)
        )
        attacking = np.array([[place_of[player] for player in sorted(mine)]])
        defenders = np.array([[place_of[player] for player in sorted(theirs)]])
        plain = chances * float(foul_chance(given, attacking, defenders)[0])
        moved = chances * float(
            foul_chance(given, attacking, defenders, more_other_fouls(teams, defending))[0]
        )
        expected[team_id] = (moved, plain)
        alone += count_loss(plain, drawn)
        with_the_team += count_loss(moved, drawn)
    other = scored.draws[OTHER]
    assert other.rows[DAY] == 2
    assert other.players[DAY] == pytest.approx(with_the_team)
    assert other.league[DAY] == pytest.approx(alone)
    assert sum(band.happened for band in scored.by[OTHER].values()) == 3
    assert sum(band.teams for band in scored.by[OTHER].values()) == pytest.approx(
        sum(moved for moved, _ in expected.values())
    )
    moved, plain = expected[LAKERS]
    assert scored.by[OTHER][band_of(moved - plain, OTHER_BANDS)].rows >= 1
    assert len(SHOOTING_BANDS) == len(OTHER_BANDS) == 4


def test_a_count_is_scored_lowest_where_what_was_expected_is_what_happens() -> None:
    assert count_loss(3.0, 3) < count_loss(2.0, 3) and count_loss(3.0, 3) < count_loss(4.5, 3)
    # Nothing expected is held a little off nothing, so that a foul that happened has a loss.
    assert count_loss(0.0, 1) == pytest.approx(count_loss(1e-6, 1)) and count_loss(0.0, 0) == pytest.approx(
        1e-6
    )


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(repo_registry(), FEATURES), "E5", {"weight": [1.0]})
    assert [dict(setting.numbers)["weight"] for setting in settings] == [0.0, 1.0]
    registries = [one.registry for one in settings]
    with visit(paths) as db:
        both = walk_team_fouls_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        apart = [walk_team_fouls(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, alone in zip(both, apart, strict=True):
        for name in (SHOOTING, OTHER):
            assert together.draws[name].players == alone.draws[name].players, name
    # With none of a team's effect used, the players' rates stand alone.
    for name in (SHOOTING, OTHER):
        assert both[0].draws[name].players[DAY] == pytest.approx(both[0].draws[name].league[DAY])
        assert both[1].draws[name].players[DAY] != pytest.approx(both[1].draws[name].league[DAY])


def test_the_team_fouls_command_gives_each_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "team-fouls", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored the team foul tendency in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as "
        "known at the pre_tip run."
    )
    assert lines[1].startswith("team shooting fouls is whether each try drew a shooting foul, by log loss.")
    assert lines[2].split()[:5] == ["team", "shooting", "fouls", "6", "scored."]
    assert lines[3].split()[:7] == ["team", "fouls", "not", "on", "a", "shot", "2"]
    assert lines[4].startswith("What was expected under each and what happened")
    assert lines[5] == " team shooting fouls, the share of tries that drew one, a row a try:"
    assert lines[6].split() == ["rows", "players", "teams", "happened"]
    assert [line[2:28].strip() for line in lines[7:12]] == [
        "2 points or more below",
        "0.5 to 2 points below",
        "within 0.5 points",
        "0.5 to 2 points above",
        "2 points or more above",
    ]
    assert lines[12] == " team fouls not on a shot, the fouls a team drew, a row a team in a game:"
    assert [line[2:28].strip() for line in lines[14:19]] == [
        "1 fouls or more fewer",
        "0.3 to 1 fouls fewer",
        "within 0.3 fouls",
        "0.3 to 1 fouls more",
        "1 fouls or more more",
    ]
    assert lines[-1] == "0 games had no league number to start from and 0 had no chance loaded."
    assert "the season held back" in run(
        "backtest", "team-fouls", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_the_team_foul_tendency(home: Path) -> None:
    planted(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "E5", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "team-shooting-fouls", "--set", "weight=0.5,1").splitlines()
    assert lines[0] == (
        "Tried 3 settings of E5 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on whether a try drew a shooting foul, with what the defending team adds, on 6 scored "
        "under each, the best first:"
    )
    assert lines[2].split() == ["weight", "log", "loss"]
    others = run(*asked, "--draw", "team-other-fouls", "--k", "5").splitlines()
    assert others[1].startswith("The loss of a count on the fouls not on a shot a team drew")
    assert others[2].split() == ["k", "loss"]
    refused = run(
        "backtest", "tune", "D7", "--from", "2025-01-20", "--to", "2025-01-20",
        "--draw", "team-other-fouls", "--k", "5", code=1,
    )  # fmt: skip
    assert "The draw of team fouls not on a shot is scored from E5, and D7 isn't one of them" in refused
