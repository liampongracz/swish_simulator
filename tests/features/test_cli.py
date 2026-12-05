"""The swish features commands: what a person types to see the registry and to build one game."""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.db import visit
from swish.features import cli, read_registry
from swish.features.cli import cutoff_from
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, add_game, repo_registry
from tests.helpers import repo_paths

NOW = datetime(2026, 12, 5, 15, tzinfo=UTC)
GAME = "0022500615"


@pytest.fixture
def paths(home: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """A database as `swish db migrate` and `swish db seed` leave it, with the Lakers at Denver on 20
    January 2026 after games on the 17th and the 19th."""
    monkeypatch.setattr(cli, "new_now", lambda: NOW)
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_game(paths, GAME, date(2026, 1, 20), LAKERS, NUGGETS, status="scheduled")
    return paths


def run(*arguments: str, code: int = 0) -> str:
    """Run one features command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, ["features", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_the_registry_command_lists_each_feature_and_names_the_feature_set(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    lines = run("registry").splitlines()
    assert lines[0] == f"Feature set {registry.feature_set_id}: {registry.description}"
    assert "  G1  Rest                        stage 1  candidate  version 1  Current" in lines
    assert lines[-1] == f"{len(registry.features)} built."


def test_the_build_command_says_what_it_built_and_writes_the_feature_set_down(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    lines = run("build", GAME, "--at", "2026-01-20 17:00").splitlines()
    assert lines[:3] == [
        f"Game {GAME} of 2026-01-20, team {LAKERS} at team {NUGGETS}, "
        "as known at 2026-01-20 17:00:00 Eastern.",
        f"Feature set {registry.feature_set_id}, stage 1.",
        "  G1  Rest                        8 values, 2 missing",
    ]
    assert lines[-1].startswith("Context ") and len(lines[-1]) == len("Context ") + 64

    with visit(paths) as db:
        assert db.execute(
            "SELECT feature_set_id, cache_path, created_at FROM model.feature_sets"
        ).fetchall() == [(registry.feature_set_id, f"features/{registry.feature_set_id}", NOW)]
    [saved] = paths.features.rglob("*.parquet")
    assert saved.name == "20260120T220000Z.stage1.parquet"

    # The same moment written with its zone is the same context, read back from its file.
    assert run("build", GAME, "--at", "2026-01-20T22:00:00+00:00").splitlines() == lines
    assert run("build", GAME, "--at", "2026-01-20 17:00", "--fresh").splitlines() == lines


def test_the_build_command_prints_every_value_when_asked(paths: Paths) -> None:
    output = run("build", GAME, "--at", "2026-01-20 17:00", "--values")
    assert f"  G1 rest_days team {LAKERS}: 1.0\n" in output
    assert f"  G1 is_three_in_four team {LAKERS}: 1.0\n" in output
    # Denver hasn't played this season, so its rest is missing, and says so.
    assert f"  G1 rest_days team {NUGGETS}: missing\n" in output


def test_a_cutoff_is_eastern_unless_it_says_otherwise() -> None:
    assert cutoff_from("2026-01-20 17:00") == datetime(2026, 1, 20, 22, tzinfo=UTC)
    assert cutoff_from("2026-07-01 17:00") == datetime(2026, 7, 1, 21, tzinfo=UTC)
    assert cutoff_from("2026-01-20T17:00:30-08:00") == datetime(2026, 1, 21, 1, 0, 30, tzinfo=UTC)


def test_the_build_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    assert "isn't a time swish can read" in run("build", GAME, "--at", "five o'clock", code=1)
    assert "The schedule has no game 0029999999" in run(
        "build", "0029999999", "--at", "2026-01-20 17:00", code=1
    )
    assert "A game is projected before it starts" in run("build", GAME, "--at", "2026-01-20 19:30", code=1)
    assert "There is no stage 7" in run("build", GAME, "--at", "2026-01-20 17:00", "--stage", "7", code=1)
