"""The swish backtest commands."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from tests.backtest.test_walk import ANT, BEN, add_game, add_line
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, add_roster_spell, eastern
from tests.helpers import repo_paths


@pytest.fixture
def paths(home: Path) -> Paths:
    """A database as `swish db migrate` and `swish db seed` leave it, with three games of a week in
    January 2025 and a game of the season before."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    add_game(paths, "0022400900", date(2024, 3, 1), KNICKS, CELTICS, score=(100, 120), season=2023)
    add_game(paths, "0022500501", date(2025, 1, 13), LAKERS, NUGGETS, score=(100, 110))
    add_game(paths, "0022500503", date(2025, 1, 15), LAKERS, KNICKS, score=(105, 99))
    add_game(paths, "0022500504", date(2025, 1, 17), NUGGETS, LAKERS, score=(120, 100))
    for game_id, minutes, points in (("0022500501", 30, 20), ("0022500503", 34, 26), ("0022500504", 26, 14)):
        add_line(paths, game_id, ANT, LAKERS, minutes, points)
    add_line(paths, "0022500501", BEN, NUGGETS, 36, 30)
    for player_id, team_id in ((ANT, LAKERS), (BEN, NUGGETS)):
        add_roster_spell(paths, player_id, team_id, eastern(date(2025, 1, 1), 9))
    return paths


def run(*arguments: str, code: int = 0) -> str:
    """Run one swish command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_the_references_command_scores_each_reference_over_the_dates(paths: Paths) -> None:
    assert "There is no working copy" in run(
        "backtest", "references", "--from", "2025-01-13", "--to", "2025-01-19", code=1
    )
    run("db", "copy")

    lines = run("backtest", "references", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()

    assert lines[:4] == [
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 3 games on 3 dates.",
        "Minutes, for each player who played:",
        # Ant on Wednesday, 30 against 34, and on Friday, 32 against 26. Nobody had a game before Monday,
        # and Ben sat on Friday.
        "  season average        2 projected. Mean absolute error 5.000, bias +1.000. 2 who played had no "
        "projection.",
        "  last five games       2 projected. Mean absolute error 5.000, bias +1.000. 2 who played had no "
        "projection.",
    ]
    assert lines[4] == (
        "  Last five against the season average, on the 2 both projected: +0.000 (+0.000 to +0.000 in 90% "
        "of resamples of the dates). Better in 0.0% of them."
    )
    assert "Points, for each player who played:" in lines
    # Last season's one game stands in for the league: the home team by 20, and 220 points. The home
    # teams won by 10, lost by 6 and lost by 20, on totals of 210, 204 and 220.
    assert lines[-5:] == [
        "Margin, for each game:",
        "  league average        3 projected. Mean absolute error 25.333, bias +25.333.",
        "Total, for each game:",
        "  league average        3 projected. Mean absolute error 8.667, bias +8.667.",
        "1 times the season average projected a rostered player who then didn't play. Those are left out.",
    ]


def test_the_references_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    assert "isn't a date. Write --from like 2026-11-20." in run(
        "backtest", "references", "--from", "January", "--to", "2025-01-19", code=1
    )
    assert "There is no evening run." in run(
        "backtest", "references", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "evening", code=1
    )
    assert "No finished regular season game from 2028-01-12 to 2028-01-18" in run(
        "backtest", "references", "--from", "2028-01-12", "--to", "2028-01-18", code=1
    )


def test_the_references_command_leaves_the_season_held_back_alone_unless_told(paths: Paths) -> None:
    add_game(paths, "0022500001", date(2025, 10, 21), LAKERS, CELTICS, season=2025)
    run("db", "copy")
    asked = ("backtest", "references", "--from", "2025-10-21", "--to", "2025-10-21")
    assert "reaches into 2025-26, the season held back" in run(*asked, code=1)
    assert run(*asked, "--holdout").splitlines()[0] == (
        "Walked 2025-10-21 to 2025-10-21 at the afternoon cutoff: 1 games on 1 dates."
    )
