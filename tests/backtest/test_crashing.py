"""Scoring crashing the glass, on a game planted by hand."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.crashing import (
    BANDS,
    FEATURES,
    Crashed,
    crashing_registry,
    score_fives,
    walk_crashing,
    walk_crashing_each,
)
from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.tendencies import _loss, band_of
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import transaction, visit
from swish.features import Context, build_context
from swish.models import shares
from swish.models.crashing import Crashing, crashing, more_offensive, to_the_offense
from swish.models.shares import OFFENSIVE
from tests.backtest.test_baseline import run
from tests.backtest.test_credits import plant
from tests.features.helpers import LAKERS, NUGGETS, database, eastern, repo_registry
from tests.features.test_offense import LAKERS_FIVE, NUGGETS_FIVE

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The rebounded misses of the 20th and how many went to the offense: one of the Lakers' two, as a
# team's, and Denver's one.
LAKERS_GOT, NUGGETS_GOT = (1, 2), (1, 1)


def planted(paths: Paths, season: int = 2025) -> None:
    """The games the shares beside the shooter are scored on, with each team's possessions counted
    as a loaded game's are: a fit reads no game without them."""
    plant(paths, season)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.team_games SET possessions = 100")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    return paths


def tonight(paths: Paths) -> Context:
    registry = crashing_registry(repo_registry())
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def offense_alone(context: Context, five: tuple[int, ...], against: tuple[int, ...]) -> float:
    given = shares.shares(context)
    assert given is not None
    chances = shares.rebound(given, sorted(five), sorted(against))
    return sum(chance for (side, _), chance in chances.items() if side == OFFENSIVE)


def test_only_the_shares_and_crashing_the_glass_are_built() -> None:
    registry = crashing_registry(repo_registry())
    built = tuple(declared.feature_id for declared in registry.at_stage(2))
    assert set(built) == set(FEATURES) == {"C4", "C9", "C10", "D3", "D6", "E3"}
    assert registry.at_stage(1) == ()


def test_each_rebounded_miss_is_scored_with_the_teams_in_and_without(paths: Paths) -> None:
    registry = crashing_registry(repo_registry())
    with visit(paths) as db:
        crashed = walk_crashing(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_crashing(db, DAY, DAY, "pre_tip", registry)
    assert (crashed.games, crashed.dates, crashed.without_numbers, crashed.without_rebounds) == (1, 1, 0, 0)
    context = tonight(paths)
    teams = crashing(context)
    assert teams is not None
    lakers = offense_alone(context, LAKERS_FIVE, NUGGETS_FIVE)
    nuggets = offense_alone(context, NUGGETS_FIVE, LAKERS_FIVE)
    lakers_moved = to_the_offense(lakers, more_offensive(teams, LAKERS, NUGGETS))
    nuggets_moved = to_the_offense(nuggets, more_offensive(teams, NUGGETS, LAKERS))
    # The 8th left each team an effect of its own, so each chance is moved a little, the way its
    # two teams' effects add up to.
    assert lakers_moved != lakers and nuggets_moved != nuggets
    assert (lakers_moved < lakers) == (more_offensive(teams, LAKERS, NUGGETS) < 0)
    assert crashed.draw.rows[DAY] == 3
    assert crashed.draw.players[DAY] == pytest.approx(
        _loss(lakers_moved, *LAKERS_GOT) + _loss(nuggets_moved, *NUGGETS_GOT)
    )
    assert crashed.draw.league[DAY] == pytest.approx(
        _loss(lakers, *LAKERS_GOT) + _loss(nuggets, *NUGGETS_GOT)
    )
    compared = crashed.draw.compared()
    assert compared is not None and compared.rows == 3
    # What was expected and what happened, by how far the teams moved the offense's share.
    assert sum(band.rows for band in crashed.by.values()) == 3
    assert sum(band.happened for band in crashed.by.values()) == 2
    assert sum(band.teams for band in crashed.by.values()) == pytest.approx(2 * lakers_moved + nuggets_moved)
    assert sum(band.league for band in crashed.by.values()) == pytest.approx(2 * lakers + nuggets)
    assert crashed.by[band_of(lakers_moved - lakers, BANDS)].rows >= 2


def test_a_five_is_put_in_the_band_the_teams_move_it_to() -> None:
    crashed = Crashed("pre_tip")
    league = shares.PlayerShares((0.5,) * 5, 0.2, 0.05, 0.15, (0.1,) * 3)
    given = shares.Shares({}, league, 0.05, 0.1)
    teams = Crashing(1.0, 0.0, {("offense", LAKERS): 0.5})
    score_fives(crashed, DAY, given, teams, LAKERS, NUGGETS, LAKERS_FIVE, NUGGETS_FIVE, 10, 4)
    score_fives(crashed, DAY, given, teams, NUGGETS, LAKERS, NUGGETS_FIVE, LAKERS_FIVE, 5, 1)
    alone = (5 * 0.05 + 0.05) / (5 * 0.05 + 0.05 + 5 * 0.15 + 0.1)
    moved = to_the_offense(alone, 0.5)
    # The Lakers' offense is moved by more than three points, and Denver's by nothing.
    assert moved - alone > BANDS[-1]
    assert (crashed.by[4].rows, crashed.by[4].happened) == (10, 4)
    assert crashed.by[4].teams == pytest.approx(10 * moved) and crashed.by[4].league == pytest.approx(
        10 * alone
    )
    assert (crashed.by[2].rows, crashed.by[2].happened) == (5, 1)
    assert crashed.by[2].teams == pytest.approx(5 * alone)
    assert crashed.draw.rows[DAY] == 15
    assert crashed.draw.players[DAY] == pytest.approx(_loss(moved, 4, 10) + _loss(alone, 1, 5))
    assert crashed.draw.league[DAY] == pytest.approx(_loss(alone, 4, 10) + _loss(alone, 1, 5))


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(repo_registry(), FEATURES), "E3", {"weight": [0.0]})
    assert [dict(setting.numbers)["weight"] for setting in settings] == [0.0, 1.0]
    registries = [one.registry for one in settings]
    with visit(paths) as db:
        both = walk_crashing_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        alone = [walk_crashing(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, apart in zip(both, alone, strict=True):
        assert together.draw.players == apart.draw.players
    # With none of a team's effect used, the players' shares stand alone.
    assert both[0].draw.players[DAY] == pytest.approx(both[0].draw.league[DAY])
    assert both[1].draw.players[DAY] != pytest.approx(both[1].draw.league[DAY])
    assert both[0].draw.league == both[1].draw.league


def test_the_crashing_command_gives_the_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "crashing", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored crashing the glass in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known "
        "at the pre_tip run."
    )
    assert lines[1].startswith("Whether each rebounded miss went to the offense, by log loss.")
    assert lines[2].split()[:2] == ["3", "scored."]
    assert "in 90% of resamples of the dates). Better in" in lines[2]
    assert lines[3].startswith("The offense's share of the rebounds expected under each")
    assert lines[4].split() == ["rows", "players", "teams", "happened"]
    assert [line[2:28].strip() for line in lines[5:10]] == [
        "3 points or more below",
        "1 to 3 points below",
        "within 1 points",
        "1 to 3 points above",
        "3 points or more above",
    ]
    assert sum(int(line[28:38]) for line in lines[5:10]) == 3
    assert lines[-1] == "0 games had no league number to start from and 0 had no rebounded miss loaded."
    assert "the season held back" in run(
        "backtest", "crashing", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_crashing_the_glass(home: Path) -> None:
    planted(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "E3", "--from", "2025-01-20", "--to", "2025-01-20", "--draw", "crashing")
    lines = run(*asked, "--set", "weight=0,0.5").splitlines()
    assert lines[0] == (
        "Tried 3 settings of E3 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on whether a rebounded miss went to the offense, with what the two teams add, on 3 "
        "scored under each, the best first:"
    )
    assert lines[2].split() == ["weight", "log", "loss"]
    assert sorted(line.split()[0] for line in lines[3:6]) == ["0", "0.5", "1"]
    refused = run(
        "backtest",
        "tune",
        "E1",
        "--from",
        "2025-01-20",
        "--to",
        "2025-01-20",
        "--draw",
        "crashing",
        "--k",
        "5",
        code=1,
    )
    assert "The draw of crashing the glass is scored from E3, and E1 isn't one of them" in refused
