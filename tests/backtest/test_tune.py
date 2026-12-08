"""Trying a feature's numbers: every setting of a grid as a registry of its own, and the command that
walks the baseline under each."""

import re
from datetime import date

import pytest

from swish.backtest import BacktestError
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.features import read_registry
from tests.backtest.test_baseline import FIRST_GAME, run
from tests.backtest.test_baseline import paths as paths  # The planted season and its week of games.
from tests.backtest.test_walk import add_game
from tests.features.helpers import CELTICS, LAKERS, entry, registry_with, repo_registry


def test_every_combination_of_the_grid_is_a_registry_of_its_own() -> None:
    settings = settings_to_try(repo_registry(), "I1", {"k": [4.0, 30.0], "offseason_games": [6.0, 24.0]})
    # The four of the grid, and the registry's own, which the grid left out.
    assert [setting.numbers for setting in settings] == [
        (("k", 4.0), ("offseason_games", 6.0)),
        (("k", 4.0), ("offseason_games", 24.0)),
        (("k", 8.0), ("offseason_games", 12.0)),
        (("k", 30.0), ("offseason_games", 6.0)),
        (("k", 30.0), ("offseason_games", 24.0)),
    ]
    assert [setting.is_registered for setting in settings] == [False, False, True, False, False]
    assert len({setting.registry.feature_set_id for setting in settings}) == 5
    assert settings[2].registry.feature_set_id == read_registry(repo_registry()).feature_set_id
    # Only the one feature's numbers differ, and a number the grid left out stays as it was.
    [changed] = [declared for declared in settings[0].registry.features if declared.feature_id == "I1"]
    assert (changed.settings.k, changed.settings.tuned, changed.settings.half_life_games) == (
        4.0,
        {"offseason_games": 6.0},
        20,
    )
    [other] = [declared for declared in settings[0].registry.features if declared.feature_id == "I2"]
    assert other.settings == repo_registry().features["I2"]


def test_no_decay_is_a_half_life_to_try_and_the_registrys_setting_is_tried_once() -> None:
    settings = settings_to_try(repo_registry(), "I2", {"half_life_games": [20.0, None, 40.0, 20.0]})
    assert [setting.numbers for setting in settings] == [
        (("half_life_games", 20.0),),
        (("half_life_games", 40.0),),
        (("half_life_games", None),),
    ]
    assert [setting.is_registered for setting in settings] == [True, False, False]


def test_a_grid_that_cannot_be_tried_is_refused() -> None:
    registry = repo_registry()
    with pytest.raises(BacktestError, match="The registry builds no feature Z9"):
        settings_to_try(registry, "Z9", {"k": [1.0]})
    with pytest.raises(BacktestError, match="The registry builds no feature A9"):
        settings_to_try(registry_with({"A9": entry(status="dropped")}), "A9", {"k": [1.0]})
    with pytest.raises(
        BacktestError,
        match=re.escape("I1 has no number called offseason. It has half_life_games, k, offseason_games"),
    ):
        settings_to_try(registry, "I1", {"offseason": [1.0]})
    with pytest.raises(BacktestError, match="Give at least one value"):
        settings_to_try(registry, "I1", {})
    with pytest.raises(
        BacktestError, match=re.escape("I1 can't be set that way. k: Input should be greater than 0")
    ):
        settings_to_try(registry, "I1", {"k": [0.0]})
    with pytest.raises(BacktestError, match="That is 122 settings of I1"):
        settings_to_try(
            registry,
            "I1",
            {"k": [float(k) for k in range(100, 111)], "offseason_games": [float(g) for g in range(11)]},
        )


def test_the_tune_command_lists_the_settings_from_the_best_and_compares_it_with_the_registrys(
    paths: Paths,
) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "I1", "--from", "2025-01-13", "--to", "2025-01-19")
    lines = run(*asked, "--k", "0.000001,8,60").splitlines()

    assert lines[:3] == [
        "Tried 3 settings of I1 over 2025-01-13 to 2025-01-19 at the afternoon cutoff: 3 games on 3 dates.",
        "The baseline's mean absolute error under each, the best on the margin first:",
        "                   k            margin             total",
    ]
    # The week's games went exactly as planted, so the less the ratings are pulled, the better. What
    # is left with nearly no pull is from the effects of rest, travel and altitude, which a dozen
    # games can't fit.
    assert [line.split()[0] for line in lines[3:6]] == ["1e-06", "8", "60"]
    assert lines[4].endswith("   the registry's") and not lines[3].endswith("the registry's")
    margins = [float(line.split()[1]) for line in lines[3:6]]
    assert margins == sorted(margins) and margins[0] < 1.0
    assert lines[6] == "Margin: the best is k 1e-06."
    assert lines[7].startswith("  It against the registry's, on the 3 both projected: -")
    assert lines[-1].startswith("The best of 3 settings looks better than it is.")

    # Listed by the total, and with nothing better than the registry's to report.
    lines = run(*asked, "--k", "60", "--by", "total", "--run", "morning").splitlines()
    assert lines[1] == "The baseline's mean absolute error under each, the best on the total first:"
    assert lines[3].endswith("   the registry's") and lines[4].split()[0] == "60"
    assert lines[5:] == [
        "Margin: the registry's setting is the best.",
        "Total: the registry's setting is the best.",
    ]


def test_the_tune_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    asked = ("backtest", "tune", "I1", "--from", "2025-01-13", "--to", "2025-01-19")
    assert "There is no working copy" in run(*asked, "--k", "8", code=1)
    run("db", "copy")
    assert '"ten" isn\'t a number. Write --k as numbers with commas between' in run(
        *asked, "--k", "ten", code=1
    )
    assert '"offseason_games" names no values' in run(*asked, "--set", "offseason_games", code=1)
    assert "I1 has no number called summer" in run(*asked, "--set", "summer=1,2", code=1)
    assert "Give at least one value to try" in run(*asked, code=1)
    assert "by entered or by a box score statistic such as points, not by fouls" in run(
        *asked, "--k", "8", "--by", "fouls", code=1
    )
    assert "No finished regular season game from 2028-01-12 to 2028-01-18" in run(
        "backtest", "tune", "I1", "--from", "2028-01-12", "--to", "2028-01-18", "--k", "8", code=1
    )
    # The season held back is never tuned on, and the command has no way to ask.
    add_game(paths, "0022500001", date(2025, 10, 21), LAKERS, CELTICS, season=2025)
    run("db", "copy")
    assert "reaches into 2025-26, the season held back" in run(
        "backtest", "tune", "I1", "--from", "2025-10-21", "--to", "2025-10-21", "--k", "8", code=1
    )
    assert FIRST_GAME  # The fixture's first game is among those the command walked above.
