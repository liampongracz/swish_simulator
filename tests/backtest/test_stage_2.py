"""Every backtest of stage 2 run by one command, on a game planted by hand."""

from pathlib import Path

import pytest

from swish.common import Paths
from tests.backtest.test_baseline import run
from tests.backtest.test_crashing import planted
from tests.features.helpers import database

NAMES = (
    "draws",
    "tendencies",
    "rotation",
    "benching",
    "fouls",
    "closing",
    "other-fouls",
    "swings",
    "lineups",
    "role-priors",
    "crashing",
    "team-fouls",
    "creation",
    "sizes",
    "lineup-pace",
    "referees",
    "handling",
)
ON_THE_20TH = ("--from", "2026-01-20", "--to", "2026-01-20")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    run("db", "copy")
    return paths


def headings(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("=== swish backtest ")]


def test_each_backtest_of_stage_2_runs_in_turn_under_its_name(paths: Paths) -> None:
    output = run("backtest", "stage-2", *ON_THE_20TH, "--holdout", "--only", "crashing,sizes")
    assert headings(output) == ["=== swish backtest crashing ===", "=== swish backtest sizes ==="]
    lines = output.splitlines()
    # Each one's own output follows its name, as its own command gives it, and then its minutes.
    alone = run("backtest", "crashing", *ON_THE_20TH, "--holdout").splitlines()
    assert lines[1 : 1 + len(alone)] == alone
    assert lines[1 + len(alone)].endswith(" minutes)") and lines[2 + len(alone)] == ""
    assert "Scored rebounding size in 1 games on 1 dates" in output
    assert lines[-1] == "2 of 2 ran to the end."
    # Without --only every one of them runs, in the order they are listed.
    whole = run("backtest", "stage-2", *ON_THE_20TH, "--holdout")
    assert headings(whole) == [f"=== swish backtest {name} ===" for name in NAMES]
    assert whole.splitlines()[-1] == f"{len(NAMES)} of {len(NAMES)} ran to the end."


def test_one_that_stops_says_why_and_the_rest_still_run(paths: Paths) -> None:
    # Without --holdout every one of them refuses the season held back, each in its turn.
    output = run("backtest", "stage-2", *ON_THE_20TH, code=1)
    assert headings(output) == [f"=== swish backtest {name} ===" for name in NAMES]
    stopped = [line for line in output.splitlines() if line.startswith("Stopped: ")]
    assert len(stopped) == len(NAMES) and all("the season held back" in line for line in stopped)
    assert output.splitlines()[-1] == f"0 of {len(NAMES)} ran to the end. Stopped: {', '.join(NAMES)}."


def test_a_name_that_is_not_a_backtest_of_stage_2_is_refused(paths: Paths) -> None:
    refused = run("backtest", "stage-2", *ON_THE_20TH, "--only", "crashing,baseline", code=1)
    assert "--only takes the names of stage 2's backtests, and baseline was given." in refused
    assert "=== swish backtest" not in refused
