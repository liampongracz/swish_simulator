"""The swish simulate commands."""

from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.simulator import cli, files
from swish.simulator.rates import stand_in
from tests.helpers import seeded_database
from tests.models.test_baseline import GAME, context
from tests.simulator.helpers import SEED, season, stage_1_context, stage_2_context


@pytest.fixture
def paths(home: Path) -> Paths:
    """A database as `swish db migrate` and `swish db seed` leave it."""
    return seeded_database(home)


def run(*arguments: str, code: int = 0) -> str:
    """Run one swish command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_the_speed_command_times_the_loop_and_checks_what_it_played(paths: Paths) -> None:
    lines = run("simulate", "speed", "--sims", "300").splitlines()
    assert lines[0].startswith("300 games in ") and "seconds on one core" in lines[0]
    # A short run isn't held to the target.
    assert lines[1].startswith("  The target is 10,000 games in under 60 seconds. A short run")
    assert lines[2].startswith("  Team 1 at home 1") and "Margin" in lines[3] and "Total 2" in lines[3]
    assert lines[-1] == "  Every run check passed."


def test_the_speed_command_times_held_substitutions_too(paths: Paths) -> None:
    lines = run("simulate", "speed", "--sims", "300", "--stage", "3").splitlines()
    assert lines[0].startswith("300 games in ") and lines[-1] == "  Every run check passed."
    assert "times stage 2 or 3" in run("simulate", "speed", "--stage", "1", code=1)


def test_the_league_command_counts_a_seasons_rates_and_replays_it(paths: Paths) -> None:
    season(paths, 10, seed=SEED + 1)
    assert "There is no working copy" in run("simulate", "league", "--season", "2025-26", "--holdout", code=1)
    run("db", "copy")
    # The test's games are of the season held back, which is played only when asked for.
    assert "2025-26 is the season held back" in run("simulate", "league", "--season", "2025-26", code=1)

    lines = run("simulate", "league", "--season", "2025-26", "--sims", "150", "--holdout").splitlines()

    assert lines[0] == "The league's rates, counted from the 10 regular games of the season starting in 2025:"
    assert lines[1].startswith("  A chance takes 12.") and "The lengths are scaled by" in lines[1]
    at = lines.index(
        "Replayed 10 games 150 times each: 1,500 simulated games in " + lines[5].split(" in ")[1]
    )
    assert lines[at + 1].split() == ["real", "simulated", "apart"]
    named = [line.split()[0] for line in lines[at + 2 : at + 6]]
    assert named == ["*pace", "*scoring", "*free", "*offensive"]
    assert all(line.endswith("  matched") for line in lines[at + 2 : at + 6])
    assert "  Run check minutes: passed." in lines and "  Run check result: passed." in lines
    assert any(line.startswith("  A player's replayed time on the floor is 0.0 seconds") for line in lines)
    assert any(line.startswith("  The margin is spread ") for line in lines)
    assert lines[-1] == "Step S2's check passes."


def test_the_league_command_replays_at_stage_3(paths: Paths) -> None:
    season(paths, 10, seed=SEED + 1)
    run("db", "copy")
    asked = ("simulate", "league", "--season", "2025-26", "--sims", "150", "--holdout", "--stage")
    # The season is too short for a Monday to have fitted anything, so only the changes of the five
    # are stage 3's, and at the league's rates they move nothing.
    assert run(*asked, "3").splitlines()[-1] == "Step S2's check passes."
    assert "replays at stage 2 or 3" in run(*asked, "1", code=1)


def test_the_league_command_fails_where_the_loop_doesnt_match_the_league(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    season(paths, 10, seed=SEED + 1)
    run("db", "copy")
    # The loop is handed rates that make eight shots in a hundred fewer than the season did.
    colder = replace(stand_in(), make=tuple(share - 0.08 for share in stand_in().make))
    monkeypatch.setattr(cli, "count_rates", lambda db, season, season_type: colder)

    said = run("simulate", "league", "--season", "2025", "--sims", "20", "--games", "3", "--holdout", code=1)

    assert "Replayed 3 games 20 times each: 60 simulated games" in said
    scoring = next(line for line in said.splitlines() if line.startswith(" *scoring"))
    assert scoring.endswith("NOT within 0.5") and said.splitlines()[-1] == "Step S2's check FAILS."


def test_the_league_command_says_what_it_cant_read(paths: Paths) -> None:
    run("db", "copy")
    assert "No regular game of the season starting in 2025" in run(
        "simulate", "league", "--season", "2025-26", "--holdout", code=1
    )
    assert '"twenty" isn\'t a season' in run("simulate", "league", "--season", "twenty", code=1)


def test_the_game_command_draws_stage_1_from_the_games_context(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str]] = []

    def built(
        db: object, paths: object, registry: object, game_id: str, cutoff: object, stage: int
    ) -> object:
        asked.append((game_id, str(cutoff)))
        assert stage == 1
        return stage_1_context()

    monkeypatch.setattr(cli, "build_context", built)

    lines = run("simulate", "game", GAME.game_id, "--at", "2026-01-20 17:00", "--sims", "400").splitlines()

    # A cutoff with no zone is Eastern time.
    assert asked == [(GAME.game_id, "2026-01-20 17:00:00-05:00")]
    assert lines[0].startswith(f"Game {GAME.game_id} at stage 1: 400 simulated games in ")
    assert lines[1].startswith("  Team 1610612743 at home 11") and "The home team wins" in lines[2]
    assert lines[3:] == ["  Every run check passed."] and not any(paths.runs.iterdir())

    kept = run("simulate", "game", GAME.game_id, "--at", "2026-01-20T17:00-05:00", "--sims", "400", "--keep")
    folder = Path(kept.splitlines()[-1].removeprefix("  Kept at "))
    assert folder.parent == paths.runs / GAME.game_id
    assert files.read_simulations(folder).games == 400 and files.read_record(folder).run_type == "what_if"


def test_the_game_command_plays_stage_2_with_the_leagues_rates_of_the_season_before(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    seasons: list[int] = []

    def counted(db: object, season: int) -> object:
        seasons.append(season)
        return stand_in()

    monkeypatch.setattr(cli, "build_context", lambda *asked, stage: stage_2_context())
    monkeypatch.setattr(cli, "count_rates", counted)
    lines = run(
        "simulate", "game", GAME.game_id, "--at", "2026-01-20 17:00", "--sims", "200", "--stage", "2"
    ).splitlines()
    assert seasons == [GAME.season - 1]
    assert lines[0].startswith(f"Game {GAME.game_id} at stage 2: 200 simulated games in ")
    assert "  Each player's average minutes, simulated and by stage 1:" in lines
    assert sum(line.startswith("    team ") for line in lines) == 16
    assert lines[-1] == "  Every run check passed."
    third = run(
        "simulate", "game", GAME.game_id, "--at", "2026-01-20 17:00", "--sims", "200", "--stage", "3"
    ).splitlines()
    assert third[0].startswith(f"Game {GAME.game_id} at stage 3: 200 simulated games in ")
    assert sum(line.startswith("    team ") for line in third) == 16
    assert third[-1] == "  Every run check passed."
    assert "at stage 1, 2 or 3" in run(
        "simulate", "game", GAME.game_id, "--at", "2026-01-20 17:00", "--stage", "4", code=1
    )


def test_the_game_command_says_why_a_game_cant_be_simulated(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_context", lambda *asked, stage: context())
    said = run("simulate", "game", GAME.game_id, "--at", "2026-01-20 17:00", code=1)
    assert f"The context of game {GAME.game_id} lacks the team anchors" in said
    assert "isn't a time swish can read" in run("simulate", "game", GAME.game_id, "--at", "teatime", code=1)
