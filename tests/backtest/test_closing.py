"""Scoring who closes a close game, on made-up games."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.closing import (
    FIVES as CLOSING_FIVES,
)
from swish.backtest.closing import (
    HISTORY,
    HOLDS,
    LIKELIEST,
    MOST_MINUTES,
    SHARES,
    TEMPLATES_ALONE,
    chances_of,
    close_from,
    shares_played,
    walk_closings,
)
from swish.backtest.errors import BacktestError
from swish.backtest.rotation import rotation_registry
from swish.common import Paths
from swish.db import visit
from swish.features.rotations import STEPS
from swish.models.closing import Closing
from swish.models.rotation import Templates
from tests.backtest.test_baseline import run
from tests.backtest.test_rotation import BENCH, FIVES, play
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_player,
    add_roster_spell,
    batch,
    database,
    eastern,
    repo_registry,
)
from tests.helpers import copy_of

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
IDS = (10, 11, 12, 13, 14, 15, 16)


def closing(fives: list[list[int]], weights: list[float]) -> Closing:
    return Closing(IDS, np.array(fives), np.array(weights), 5.0, 86)


def test_a_team_starts_closing_at_the_first_close_step_of_the_last_five_minutes() -> None:
    one = closing([[0, 1, 2, 3, 4]], [1.0])
    assert close_from(one, [0] * 96) == 86
    assert close_from(one, [0] * 86 + [9] * 4 + [5] * 6) == 90
    assert close_from(one, [0] * 86 + [-6] * 10) is None


def test_the_share_played_is_each_fives_own_players_on_the_floor() -> None:
    # The players at places 0 to 3 play the whole end, and the one at 5 the last six steps of
    # ten, after the one at 4.
    on = np.zeros((7, STEPS), dtype=bool)
    on[:5] = True
    on[4, 90:], on[5, 90:] = False, True
    # The templates have the five at places 0 to 4 throughout.
    fives = np.tile(np.arange(5), (1, STEPS, 1))
    templates = Templates(IDS, fives, np.array([1.0]), ("a",), np.zeros((1, 7)))
    history = closing([[0, 1, 2, 3, 5], [0, 1, 2, 3, 4]], [0.75, 0.25])
    chances = chances_of(history, closing([[0, 1, 2, 3, 4]], [1.0]), [0, 1, 2, 3, 6])
    played = shares_played(templates, chances, on, 86)
    assert played[TEMPLATES_ALONE] == pytest.approx(44.0) and played[SHARES] == pytest.approx(44.0)
    assert played[HISTORY] == pytest.approx(40.0 + 0.75 * 6 + 0.25 * 4)
    assert played[LIKELIEST] == pytest.approx(46.0) and played[MOST_MINUTES] == pytest.approx(40.0)
    # From the step the game became close at, with four steps left: all of them the sixth man's.
    assert shares_played(templates, chances, on, 92)[LIKELIEST] == pytest.approx(20.0)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """Six rounds of the three teams' usual nights, built once for the file."""
    paths = database(tmp_path_factory.mktemp("closing") / "NBA_SIM")
    with batch(paths):
        for team_id in FIVES:
            for player_id in (*FIVES[team_id], *BENCH[team_id]):
                add_player(paths, player_id)
                add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
        days = iter(range(2, 20))
        for place in range(6):
            for visitor, host in ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS)):
                play(paths, f"00225001{place}{visitor % 10}", date(2026, 1, next(days)), visitor, host)
    return paths


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """The test's own copy of those games, to which it adds tonight's."""
    return copy_of(built, home)


def test_a_close_finish_is_scored_along_the_game(paths: Paths) -> None:
    # Tonight Denver leads by three from the first possession, and both teams close as they
    # always have: the two reserves for the fourth and fifth starters.
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    add_chance(paths, TONIGHT, 1, NUGGETS, LAKERS, FIVES[NUGGETS][0], stint=0, start_margin=3)
    registry = rotation_registry(repo_registry(), also=("B8",))
    with visit(paths) as db:
        closed = walk_closings(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="held back"):
            walk_closings(db, DAY, DAY, "pre_tip", registry)
    assert (closed.games, closed.dates, closed.teams) == (1, 1, 2)
    assert (closed.not_close, closed.without_stints, closed.without_library) == (0, 0, 0)
    assert closed.without_fives == 0
    # Two teams, five players and the last ten steps.
    assert closed.steps == 100
    assert closed.played[HISTORY] == pytest.approx(100.0)
    assert closed.played[LIKELIEST] == pytest.approx(100.0)
    # The two reserves have closed every finish, which puts their shares above the two starters'.
    assert closed.played[SHARES] == pytest.approx(100.0)
    assert closed.played[TEMPLATES_ALONE] == pytest.approx(100.0, abs=3.0)
    # The five with the most minutes has the fourth or the fifth starter in it, who doesn't close.
    assert closed.played[MOST_MINUTES] <= 80.0
    assert closed.on.rows[DAY] == closed.cells == 2 * 7 * 10
    # The registry's model: the fives the team has closed with, held for half the finishes.
    assert (closed.model, closed.hold) == (HISTORY, 0.5)
    compared = closed.on.compared()
    assert compared is not None and compared.new <= compared.old
    # The model's loss is the one of its fives and its share in the table beside it.
    assert closed.held[HISTORY, 0.5] / closed.cells == pytest.approx(compared.new)
    # The five that closed, held for more of the finishes, does better each time.
    losses = [closed.held[SHARES, hold] for hold in HOLDS]
    assert losses == sorted(losses, reverse=True) and set(closed.held) == {
        (f, h) for f in CLOSING_FIVES for h in HOLDS
    }


def test_a_game_that_is_never_close_at_the_end_isnt_scored(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    add_chance(paths, TONIGHT, 1, NUGGETS, LAKERS, FIVES[NUGGETS][0], stint=0, start_margin=9)
    with visit(paths) as db:
        closed = walk_closings(
            db, DAY, DAY, "pre_tip", rotation_registry(repo_registry(), also=("B8",)), holdout=True
        )
    assert (closed.teams, closed.not_close, closed.steps) == (0, 2, 0)
    assert closed.on.compared() is None


def test_the_command_prints_the_share_played_and_the_log_loss(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    add_chance(paths, TONIGHT, 1, NUGGETS, LAKERS, FIVES[NUGGETS][0], stint=0, start_margin=3)
    run("db", "copy")
    lines = run("backtest", "closing", "--from", str(DAY), "--to", str(DAY), "--holdout").splitlines()
    assert lines[0].startswith("Scored the close finishes of 2 teams in 1 games on 1 dates")
    assert lines[1].startswith("The share of 50 player-minutes of late, close-game time")
    assert lines[3].split() == ["the", "fives", "it", "has", "closed", "with", "100.0%", "(the", "model's)"]
    assert lines[4].split() == ["the", "five", "it", "has", "closed", "with", "most", "100.0%"]
    assert lines[5].split() == ["the", "five", "with", "the", "largest", "shares", "100.0%"]
    assert lines[7].startswith("Log loss on whether each player in uniform was on the floor at each of 140")
    assert "the fives it has closed with held for 50% of the finishes" in lines[7]
    assert lines[8].startswith("The same with each five held for a share of the finishes")
    assert lines[9].split() == ["25%", "50%", "75%", "100%"]
    assert [line.split()[-5] for line in lines[10:14]] == ["with", "most", "shares", "minutes"]
    assert lines[-1].startswith("0 teams' games were never close in the last five minutes, 0 had no whole")
    assert lines[-1].endswith(
        "0 of the teams scored had no close finish of their own to take a closing five from."
    )
