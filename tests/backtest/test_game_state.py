"""Scoring the game state on a game planted as the feature's tests plant them: every five against
every five, each stint's points moved by a slope on the margin of the team with the ball."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.game_state import CLOCKS, FEATURES, MARGIN_WORDS, game_state_registry, walk_game_state
from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features.game_state import BANDS
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, batch, database
from tests.features.test_game_state import SLOPES, played
from tests.features.test_player_impact import ALONE, FIRST, SECOND, settings

TONIGHT, DAY = "0022500615", date(2026, 1, 20)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Two games the fit reads, and the game of the 20th that is scored, all planted alike."""
    paths = database(home)
    with batch(paths):
        played(paths, FIRST, date(2026, 1, 5), LAKERS, NUGGETS, (0, 1, 2))
        played(paths, SECOND, date(2026, 1, 7), NUGGETS, LAKERS, (1, 2, 3))
        played(paths, TONIGHT, DAY, LAKERS, NUGGETS, (0, 1, 3))
    return paths


def exact() -> FeaturesSettings:
    """The registry with player impact and the game state pulled by next to nothing, so the fit of
    the 19th has every player and every slope as planted."""
    return settings(I3=ALONE, H1=ALONE)


def test_only_player_impact_and_the_game_state_are_built() -> None:
    assert FEATURES == ("I3", "H1")
    assert {declared.feature_id for declared in game_state_registry(exact()).features} == {"I3", "H1"}


def test_each_stint_is_scored_with_the_game_state_and_without(paths: Paths) -> None:
    with visit(paths) as db:
        scored = walk_game_state(db, DAY, DAY, "pre_tip", game_state_registry(exact()), holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_game_state(db, DAY, DAY, "pre_tip", game_state_registry(exact()))
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_stints) == (1, 1, 0, 0)
    planted = zip(BANDS, SLOPES, strict=True)
    assert scored.slopes == {band: pytest.approx(slope, abs=1e-4) for (band, _), slope in planted}
    compared = scored.draw.compared()
    assert compared is not None and compared.rows == 72
    # The game went as planted, so the game state misses by nothing and the players alone don't.
    assert compared.new == pytest.approx(0.0, abs=1e-4) and compared.old > 1.0
    # Half the stints were led and half trailed by 10: 18 of each in each team's rows.
    behind, ahead = scored.by[(0, 1)], scored.by[(0, 3)]
    assert behind.rows + scored.by[(1, 1)].rows == 3600 and ahead.rows + scored.by[(1, 3)].rows == 3600
    for one in scored.by.values():
        if one.rows:
            assert one.teams / one.rows == pytest.approx(one.happened / one.rows, abs=1e-4)
    # A lead takes points off, and more so in the fourth quarter.
    assert scored.by[(0, 3)].happened < scored.by[(0, 1)].happened
    assert scored.by[(1, 3)].happened / scored.by[(1, 3)].rows < scored.by[(0, 3)].happened / ahead.rows


def test_the_game_state_command_gives_its_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "game-state", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored the game state in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at the "
        "pre_tip run."
    )
    assert lines[1].startswith("The slopes as of the last date")
    assert lines[2].startswith("Each team's points for each 100 possessions in each stint")
    assert lines[3].split()[:2] == ["72", "rows."]
    assert lines[4].startswith("What was expected under each and what happened")
    assert lines[5] == f" {CLOCKS[0][0].upper() + CLOCKS[0][1:]}:"
    assert lines[6].split() == ["possessions", "players", "state", "happened"]
    assert [line[2:28].strip() for line in lines[7:12]] == list(MARGIN_WORDS)
    assert lines[-1] == "0 games had no game state to start from and 0 had no stint loaded."
