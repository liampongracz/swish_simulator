"""Scoring the fouls that aren't on a shot, on chances and fouls planted by hand."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.other_fouls import CHARGED, DRAWER, FOULS, other_fouls_registry, walk_other_fouls
from swish.common import Paths
from swish.db import visit
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, batch, database, eastern, repo_registry
from tests.features.test_offense import AUSTIN, LEBRON, NIKOLA, RIM
from tests.features.test_other_fouls import Fouled, this_season

TONIGHT, DAY = "0022500615", date(2026, 1, 20)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        this_season(paths)
    return paths


def tonight(paths: Paths) -> None:
    """Tonight the Lakers have ten chances and draw two fouls not on a shot, both charged to
    Nikola and one drawn by LeBron. Denver has five and draws none."""
    game = Fouled(paths, TONIGHT, DAY)
    game.add(LEBRON, "made_fg", 10, zone=RIM)
    game.foul(NUGGETS, NIKOLA, LEBRON)
    game.foul(NUGGETS, NIKOLA)
    game.add(NIKOLA, "made_fg", 5, zone=RIM)


def test_a_games_fouls_are_scored_against_what_its_fives_were_expected_to_draw(paths: Paths) -> None:
    tonight(paths)
    registry = other_fouls_registry(repo_registry())
    with visit(paths) as db:
        fouled = walk_other_fouls(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="held back"):
            walk_other_fouls(db, DAY, DAY, "pre_tip", registry)
    assert (fouled.games, fouled.dates, fouled.teams) == (1, 1, 2)
    assert (fouled.without_rates, fouled.without_chances) == (0, 0)
    # Both fouls have Nikola among the five on defense, and one names who drew it.
    assert fouled.draws[CHARGED].rows[DAY] == 2 and fouled.draws[DRAWER].rows[DAY] == 1
    assert (fouled.unplaced, fouled.undrawn) == (0, 1)
    # One row for each team. The league has a foul on six chances in thirty: three for the
    # Lakers' ten chances and one and a half for Denver's five, before the players' own rates.
    assert fouled.draws[FOULS].rows[DAY] == 2
    cells = [cell for cell in fouled.by if cell.rows]
    assert sum(cell.rows for cell in cells) == 2
    assert sum(cell.league for cell in cells) == pytest.approx(0.2 * 15, abs=1e-4)
    assert sum(cell.happened for cell in cells) == 2
    # Nobody's chance ended at the line tonight, and one in thirty has.
    assert fouled.at_the_line.happened == 0 and fouled.at_the_line.rows == 15
    assert fouled.at_the_line.league == pytest.approx(15 / 30, abs=1e-4)
    # Tonight's two fouls, by their kind.
    assert list(fouled.kinds.values()) == [2, 0, 2, 0, 0]


def test_the_command_prints_the_three_scores(paths: Paths) -> None:
    tonight(paths)
    run("db", "copy")
    lines = run("backtest", "other-fouls", "--from", str(DAY), "--to", str(DAY), "--holdout").splitlines()
    assert lines[0].startswith("Scored the fouls not on a shot of 2 teams in 1 games on 1 dates")
    assert lines[1].startswith("Mean absolute error on the fouls not on a shot a team drew in a game, over 2")
    assert lines[2].startswith("Log loss on which of the five defenders was charged, over 2 fouls")
    assert lines[3].startswith("Log loss on which of the five on offense drew it, over 1 fouls")
    assert any(line.startswith("Chances that ended at the line with no shooting foul") for line in lines)
    assert lines[-2].startswith("Of the 2 personal fouls of these games, garbage time and all: 0 shooting")
    assert lines[-1].startswith("0 games had no league rate yet and 0 no chance loaded. 0 fouls were charged")
