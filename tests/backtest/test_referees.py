"""Scoring the referee crew, on a game planted by hand."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.referees import (
    FEATURES,
    OTHER,
    OTHER_BANDS,
    SHOOTING,
    SHOOTING_BANDS,
    referees_registry,
    walk_referees,
    walk_referees_each,
)
from swish.backtest.team_fouls import OTHER as TEAM_OTHER
from swish.backtest.team_fouls import SHOOTING as TEAM_SHOOTING
from swish.backtest.team_fouls import team_fouls_registry, walk_team_fouls
from swish.backtest.tendencies import _loss
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import transaction, visit
from swish.features import Context, build_context
from swish.models import against, referees
from swish.models.draws import offense
from swish.models.team_fouls import more_shooting_fouls, team_fouls
from tests.backtest.test_baseline import run
from tests.backtest.test_team_fouls import DAY, TONIGHT, TRIES, planted
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_foul,
    add_referee,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_offense import AUSTIN, LAKERS_FIVE, LEBRON, NIKOLA, NUGGETS_FIVE, PAINT, RIM, Planted

CREW, WHISTLING = (11, 12, 13), (21, 22, 23)


def with_crews(paths: Paths, season: int = 2025) -> None:
    """The games the team's foul tendency is scored on, each with the same crew: that of the
    box score on the 8th, and the morning's page on the 20th. Before them a game on the 5th under
    another crew, with a foul on every try and five fouls not on a shot, so that the two crews
    can be told apart."""
    planted(paths, season)
    year, games = season + 1, f"002{season % 100}00"
    earlier = Planted(paths, f"{games}500", date(year, 1, 5), season=season)
    earlier.add(LEBRON, "made_fg", 6, zone=RIM, is_shooting_foul=True, fouler=NIKOLA)
    earlier.add(NIKOLA, "made_fg", 6, zone=PAINT, is_shooting_foul=True, fouler=AUSTIN)
    for number in (1, 2, 3):
        add_foul(paths, earlier.game_id, number, NUGGETS, NIKOLA, 30.0 * number, possession=1, stint=1)
    for number in (4, 5):
        add_foul(paths, earlier.game_id, number, LAKERS, AUSTIN, 30.0 * number, possession=7, stint=1)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.team_games SET possessions = 100")
    for official in WHISTLING:
        add_referee(paths, eastern(date(year, 1, 5), 9), earlier.game_id, official, None, backfill=True)
    for official in CREW:
        add_referee(paths, eastern(date(year, 1, 8), 9), f"{games}540", official, None, backfill=True)
        add_referee(paths, eastern(date(year, 1, 20), 9), f"{games}615", official)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with_crews(paths)
    return paths


def tonight(paths: Paths) -> Context:
    registry = referees_registry(repo_registry())
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def test_only_what_the_fouls_and_the_crew_read_is_built() -> None:
    registry = referees_registry(repo_registry())
    built = {declared.feature_id for declared in registry.at_stage(2)}
    assert built == set(FEATURES) == {"C1", "C2", "C3", "C5", "C7", "C8", "C6", "D4", "D7", "E5", "G5"}


def test_each_try_and_each_teams_game_is_scored_with_the_crew_in_and_without(paths: Paths) -> None:
    registry = referees_registry(repo_registry())
    with visit(paths) as db:
        scored = walk_referees(db, DAY, DAY, "pre_tip", registry, holdout=True)
        teams_alone = walk_team_fouls(
            db, DAY, DAY, "pre_tip", team_fouls_registry(repo_registry()), holdout=True
        )
        with pytest.raises(BacktestError, match="the season held back"):
            walk_referees(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_chances) == (1, 1, 0, 0)
    context = tonight(paths)
    teams, crew = team_fouls(context), referees.crew(context)
    rates, defended = offense(context), against.defense(context)
    assert teams is not None and crew is not None and rates is not None and defended is not None
    # The 8th left its crew a number of its own for each kind of foul.
    assert referees.more_shooting_fouls(crew) != 0 and referees.more_other_fouls(crew) != 0

    # Whether each try drew a shooting foul: the crew's value goes on top of the defending team's.
    with_the_crew = without = 0.0
    for player_id, value, was_fouled in TRIES:
        defending, five = (NUGGETS, NUGGETS_FIVE) if player_id in LAKERS_FIVE else (LAKERS, LAKERS_FIVE)
        of_the_team = more_shooting_fouls(teams, defending)
        before = against.fouled_on(rates, defended, player_id, value, sorted(five), of_the_team)
        moved = against.fouled_on(
            rates, defended, player_id, value, sorted(five), of_the_team + referees.more_shooting_fouls(crew)
        )
        without += _loss(before, was_fouled, 1)
        with_the_crew += _loss(moved, was_fouled, 1)
    shooting = scored.draws[SHOOTING]
    assert shooting.rows[DAY] == 6
    assert shooting.players[DAY] == pytest.approx(with_the_crew)
    assert shooting.league[DAY] == pytest.approx(without)
    assert sum(band.happened for band in scored.by[SHOOTING].values()) == 2

    # What the crew is scored against is what the team's tendency scored, for both kinds of foul.
    for name, of_the_teams in ((SHOOTING, TEAM_SHOOTING), (OTHER, TEAM_OTHER)):
        assert scored.draws[name].league[DAY] == pytest.approx(teams_alone.draws[of_the_teams].players[DAY])
        assert scored.draws[name].players[DAY] != pytest.approx(scored.draws[name].league[DAY])
    assert scored.draws[OTHER].rows[DAY] == 2
    assert sum(band.happened for band in scored.by[OTHER].values()) == 3
    assert scored.bands == (SHOOTING_BANDS, OTHER_BANDS) and scored.names == (SHOOTING, OTHER)


def test_a_game_whose_crew_was_not_known_is_not_scored(home: Path) -> None:
    paths = database(home)
    planted(paths)
    with visit(paths) as db:
        scored = walk_referees(db, DAY, DAY, "pre_tip", referees_registry(repo_registry()), holdout=True)
    assert (scored.games, scored.without_numbers) == (1, 1)
    assert scored.draws[SHOOTING].compared() is None and scored.draws[OTHER].compared() is None


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(repo_registry(), FEATURES), "G5", {"weight": [0.0]})
    assert [dict(setting.numbers)["weight"] for setting in settings] == [0.0, 1.0]
    registries = [one.registry for one in settings]
    with visit(paths) as db:
        both = walk_referees_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        apart = [walk_referees(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, alone in zip(both, apart, strict=True):
        for name in (SHOOTING, OTHER):
            assert together.draws[name].players == alone.draws[name].players, name
    # With none of the crew's value used, the players and the teams stand alone.
    for name in (SHOOTING, OTHER):
        assert both[0].draws[name].players[DAY] == pytest.approx(both[0].draws[name].league[DAY])
        assert both[1].draws[name].players[DAY] != pytest.approx(both[1].draws[name].league[DAY])


def test_the_referees_command_gives_each_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "referees", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored the referee crew in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as "
        "known at the pre_tip run."
    )
    assert lines[1].startswith("crew shooting fouls is whether each try drew a shooting foul, by log loss.")
    assert lines[2].split()[:8] == ["crew", "shooting", "fouls", "6", "scored.", "Without", "the", "crew"]
    assert lines[3].split()[:7] == ["crew", "fouls", "not", "on", "a", "shot", "2"]
    assert lines[4] == (
        "What was expected under each and what happened, by how far the crew was expected to move it:"
    )
    assert lines[5] == " crew shooting fouls, the share of tries that drew one, a row a try:"
    assert lines[6].split() == ["rows", "without", "with", "happened"]
    assert [line[2:28].strip() for line in lines[7:12]] == [
        "1 points or more below",
        "0.3 to 1 points below",
        "within 0.3 points",
        "0.3 to 1 points above",
        "1 points or more above",
    ]
    assert lines[12] == " crew fouls not on a shot, the fouls a team drew, a row a team in a game:"
    assert lines[-1] == (
        "0 games had no crew known or no league number to start from and 0 had no chance loaded."
    )
    assert "the season held back" in run(
        "backtest", "referees", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_the_referee_crew(home: Path) -> None:
    with_crews(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "G5", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "crew-shooting-fouls", "--set", "weight=0,0.5").splitlines()
    assert lines[0] == (
        "Tried 3 settings of G5 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on whether a try drew a shooting foul, with what the crew adds, on 6 scored under "
        "each, the best first:"
    )
    assert lines[2].split() == ["weight", "log", "loss"]
    others = run(*asked, "--draw", "crew-other-fouls", "--k", "5").splitlines()
    assert others[1].startswith(
        "The loss of a count on the fouls not on a shot a team drew, with what the crew"
    )
    assert others[2].split() == ["k", "loss"]
    refused = run(
        "backtest", "tune", "E5", "--from", "2025-01-20", "--to", "2025-01-20",
        "--draw", "crew-other-fouls", "--k", "5", code=1,
    )  # fmt: skip
    assert "The draw of crew fouls not on a shot is scored from G5, and E5 isn't one of them" in refused
