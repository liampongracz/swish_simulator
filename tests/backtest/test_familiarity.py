"""Scoring how long a five has played together on a season the simulator made up."""

import pickle
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.familiarity import (
    ALL,
    EVERY_FIVE,
    LOST,
    NEW,
    NEW_TOGETHER,
    OTHER_MAKE,
    RIM_MAKE,
    SCORED,
    familiar_settings,
    score_five,
    walk_familiarity,
)
from swish.backtest.flow import Flowed
from swish.backtest.matchups import laid_ended
from swish.common import Paths
from swish.db import visit
from swish.features.lineups import OUTCOMES
from swish.models.familiarity import Familiar
from swish.simulator.players import ids_of, players_of
from tests.backtest.test_baseline import run
from tests.backtest.test_matchups import HOME_FIVE, a_row, season_with_matchups
from tests.features.helpers import LAKERS, NUGGETS, database, repo_registry
from tests.helpers import copy_of
from tests.simulator.helpers import stage_2_context

FIRST, LAST = date(2025, 10, 27), date(2025, 10, 28)
SETTINGS = familiar_settings(repo_registry(), (30000.0,))
OWN = SETTINGS.own


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """The made-up season, whose two fives had two possessions together a game: four games a day for six
    days before the first day scored, 48 of them, and 56 before the second."""
    paths = season_with_matchups(database(tmp_path_factory.mktemp("familiar") / "NBA_SIM"))
    with visit(paths) as db:
        db.execute("UPDATE core.stints SET home_possessions = 1, away_possessions = 1")
    return paths


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """A test's own copy of the made-up season."""
    return copy_of(built, home)


@pytest.fixture(scope="module")
def walked(built: Paths, tmp_path_factory: pytest.TempPathFactory) -> Flowed:
    with visit(copy_of(built, tmp_path_factory.mktemp("walked") / "NBA_SIM")) as db:
        return walk_familiarity(db, FIRST, LAST, "pre_tip", SETTINGS, holdout=True)


def test_every_score_is_on_every_five_and_on_the_new_ones(walked: Flowed) -> None:
    assert (walked.games, walked.dates) == (8, 2)
    assert (walked.without_numbers, walked.without_chances) == (0, 0)
    assert set(walked.draws) == {(name, value) for name in SCORED for value in (OWN, 30000.0)}
    for name in EVERY_FIVE:
        every, new = walked.draws[name, OWN], walked.draws[NEW[name], OWN]
        # On the first day the fives had 48 possessions together, and on the second 56.
        assert NEW_TOGETHER == 50 and set(every.rows) == {FIRST, LAST} and set(new.rows) == {FIRST}
        assert new.rows[FIRST] == every.rows[FIRST]
        assert new.players[FIRST] == pytest.approx(every.players[FIRST])


def test_the_whole_chance_is_the_sum_of_what_it_is_scored_on(walked: Flowed) -> None:
    whole = walked.draws[ALL, OWN]
    assert whole.rows == walked.draws[LOST, OWN].rows
    for side in ("players", "league"):
        for day in (FIRST, LAST):
            parts = [getattr(walked.draws[name, OWN], side)[day] for name in EVERY_FIVE if name != ALL]
            assert getattr(whole, side)[day] == pytest.approx(sum(parts))


def test_the_slopes_are_given_and_a_larger_k_moves_a_chance_less(walked: Flowed) -> None:
    assert len(walked.slopes) == 2 * len(OUTCOMES)
    assert all(games == 8 and summed for summed, games in walked.slopes.values())
    moved = {
        value: abs(walked.draws[ALL, value].players[LAST] - walked.draws[ALL, value].league[LAST])
        for value in (OWN, 30000.0)
    }
    assert 0 < moved[30000.0] < moved[OWN]


def test_dates_walked_apart_add_up_to_the_dates_walked_together(walked: Flowed, paths: Paths) -> None:
    together = Flowed("pre_tip")
    with visit(paths) as db:
        for day in (FIRST, LAST):
            # A run with workers has each stretch of dates back from a process of its own.
            part = walk_familiarity(db, day, day, "pre_tip", SETTINGS, holdout=True)
            together.add(pickle.loads(pickle.dumps(part)))
    for key, draw in walked.draws.items():
        assert together.draws[key].rows == draw.rows
        assert together.draws[key].players == pytest.approx(draw.players)
    assert together.slopes == {name: pytest.approx(one) for name, one in walked.slopes.items()}


def test_a_five_that_knows_each_other_makes_more_where_the_slope_says_so() -> None:
    rows, roster, _ = laid_ended(
        [
            a_row(HOME_FIVE[0], "made_fg", zone="restricted_area", value=2, made=True),
            a_row(HOME_FIVE[1], "missed_fg", zone="midrange", value=2),
        ],
        NUGGETS,
        LAKERS,
    )
    ids = ids_of(roster)
    count = len(ids)
    # The five has never played together, and its pairs have 20 possessions each.
    pairs = np.full((count, count), np.log1p(20))
    slopes = np.array([0.0, 0.0, 0.1, 0.1, -0.1])
    usual = np.full(count, np.log1p(20))
    # The first shooter usually has less familiar pairs around him, and nothing is known of the second.
    usual[ids.index(HOME_FIVE[0])], usual[ids.index(HOME_FIVE[1])] = 0.0, np.nan
    given = Familiar(
        ids, np.zeros(0, dtype=np.int64), np.zeros(0), pairs, np.zeros(count), usual, np.zeros(5), slopes
    )
    flowed = Flowed("pre_tip")
    players = players_of(stage_2_context(), roster)
    score_five(flowed, FIRST, rows, players, np.zeros((2, 5)), given, OWN, True)
    rim, elsewhere = flowed.draws[RIM_MAKE, OWN], flowed.draws[OTHER_MAKE, OWN]
    assert rim.players[FIRST] < rim.league[FIRST] and rim.rows[FIRST] == 1
    assert elsewhere.players[FIRST] == elsewhere.league[FIRST] and elsewhere.rows[FIRST] == 1
    assert flowed.by[LOST, "possessions together 0: none"].rows == 2


def test_the_season_held_back_is_refused(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_familiarity(db, FIRST, LAST, "pre_tip", SETTINGS)


def test_the_familiarity_command_gives_each_score(paths: Paths) -> None:
    run("db", "copy")
    dates = ("--from", str(FIRST), "--to", str(LAST), "--holdout")
    lines = run("backtest", "familiarity", *dates, "--k", "30000", "--every", "4").splitlines()
    assert lines[0].startswith("Scored familiarity in 2 games on 2 dates, 2025-10-27 to 2025-10-28")
    heads = [line for line in lines if "lower is better" in line]
    assert len(heads) == len(SCORED) and "new fives" in heads[0]
    assert sum("with k 1000*" in line for line in lines) == len(heads)
    assert sum(line.startswith("  turnover, ") for line in lines) == 2
