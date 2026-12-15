"""The swish features commands: what a person types to see the registry and to build one game."""

from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.db import visit
from swish.features import Value, cli, read_registry
from swish.features.cli import cutoff_from
from swish.features.define import Asked
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_odds_snapshot,
    add_player_game,
    eastern,
    entry,
    plant,
    registry_with,
    repo_registry,
)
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
    assert (
        "  G1  Rest                        stage 1  candidate  version 4  Current, and three seasons for "
        "the effects, k 100, effects 0"
    ) in lines
    # The registry has dropped five features, B5, C11, C13, E9 and F5, which are listed and not built.
    assert lines[-1] == f"{len(registry.features)} built, 5 dropped."


def test_the_build_command_says_what_it_built_and_writes_the_feature_set_down(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    lines = run("build", GAME, "--at", "2026-01-20 17:00").splitlines()
    assert lines[:2] == [
        f"Game {GAME} of 2026-01-20, team {LAKERS} at team {NUGGETS}, "
        "as known at 2026-01-20 17:00:00 Eastern.",
        f"Feature set {registry.feature_set_id}, stage 1.",
    ]
    assert "  G1  Rest                        8 values, 2 missing" in lines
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


# The leak check.


def test_the_leaks_command_says_what_it_took_out_and_that_no_feature_changed(paths: Paths) -> None:
    # A game of the 22nd is in the database with its result, as it is when a past day is checked.
    add_game(paths, "0022500630", date(2026, 1, 22), KNICKS, LAKERS)
    add_odds_snapshot(paths, 1, GAME, eastern(date(2026, 1, 20), 16))
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        # The books and the markets the seed files list, and the one pull with its one price.
        [(market_rows,)] = db.execute(
            "SELECT (SELECT count(*) FROM market.books) + (SELECT count(*) FROM market.markets) + 2"
        ).fetchall()
    assert run("leaks", "--at", "2026-01-20 17:00").splitlines() == [
        "Leak check as known at 2026-01-20 17:00:00 Eastern: 1 game and "
        f"{len(registry.at_stage(1))} features of feature set {registry.feature_set_id}, stage 1.",
        "It ran on a scratch copy of the test database, which is deleted. The database itself wasn't "
        "changed.",
        f"Emptied the odds tables: {market_rows} rows.",
        # The two lines of the game of the 22nd, and of the hand-kept list of coaches the six spells
        # that began after the 20th and the six that were running then and ended later.
        "Took out what was learned after the cutoff: 15 rows.",
        "  core.games                    1 emptied",
        "  core.team_games               2 emptied",
        "  core.player_games             nothing later",
        "  core.player_game_stats        nothing later",
        "  core.stints                   nothing later",
        "  core.possessions              nothing later",
        "  core.chances                  nothing later",
        "  core.events                   nothing later",
        "  core.player_matchups          nothing later",
        "  pregame.injury_reports        nothing later",
        "  pregame.lineups               nothing later",
        "  pregame.referee_assignments   nothing later",
        "  ref.rosters                   nothing later",
        "  model.overrides               nothing later",
        "  ref.coach_spells              6 gone, 6 emptied",
        "  ref.player_seasons            nothing later",
        # G1 gives 8 values, G2 6, G3 2, G4 3, I1 5, I2 4 and I4 1. With nobody on a roster, A1, A2
        # and A5 give 1 each, A6 gives none and B2 gives 2. B10 gives 2 for each team. B5 is dropped
        # and gives none.
        "No feature changed: 38 values came out the same all three times.",
    ]
    with visit(paths) as db:
        assert db.execute("SELECT count(*) FROM market.odds").fetchall() == [(1,)]
        assert db.execute("SELECT status FROM core.games WHERE game_id = '0022500630'").fetchall() == [
            ("final",)
        ]


def test_the_leaks_command_names_each_value_that_changed_and_fails(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def tomorrows_games(asked: Asked) -> Iterable[Value]:
        [(played,)] = asked.known._db.execute(
            "SELECT count(*) FROM core.games WHERE status = 'final'"
        ).fetchall()
        return [asked.value("games_played", played, team_id=asked.game.home_team_id)]

    add_game(paths, "0022500630", date(2026, 1, 22), KNICKS, LAKERS)
    plant(monkeypatch, "A9", tomorrows_games)
    monkeypatch.setattr(cli, "read_registry", lambda _: read_registry(registry_with({"A9": entry()})))
    lines = run("leaks", GAME, "--at", "2026-01-20 17:00", code=1).splitlines()
    assert lines[-2:] == [
        "1 value changed.",
        f"  A9 games_played team {NUGGETS}, game {GAME}: 3.0 before and 2.0 after. It reads past the cutoff.",
    ]


def test_the_leaks_command_says_when_it_had_nothing_later_to_take_out(paths: Paths) -> None:
    # The hand-kept list of coaches runs past any day of the seed, so it goes too.
    with visit(paths) as db:
        db.execute("DELETE FROM ref.coach_spells")
    lines = run("leaks", "--at", "2026-01-20 17:00").splitlines()
    assert lines[3] == "Took out what was learned after the cutoff: 0 rows."
    assert lines[-2:] == [
        # G1 gives 8 values, G2 6, G3 2, G4 3, I1 5, I2 4 and I4 1. With nobody on a roster, A1, A2
        # and A5 give 1 each, A6 gives none and B2 gives 2. B10 gives 2 for each team. B5 is dropped
        # and gives none.
        "No feature changed: 38 values came out the same all three times.",
        "But nothing in the database was learned after this cutoff, so the check couldn't have shown "
        "a feature reading past it. Run it again with an earlier cutoff.",
    ]


def test_the_leaks_command_says_when_no_game_is_left_to_check(paths: Paths) -> None:
    assert "No game of that day was still to tip at 2026-01-20 21:00:00 Eastern." in run(
        "leaks", "--at", "2026-01-20 21:00", code=1
    )


def test_the_build_command_says_which_features_gave_a_table_and_prints_its_entries(paths: Paths) -> None:
    # A Laker played Saturday's game, so the league has a chance of entering by rank as of Monday.
    add_player_game(paths, "0022500601", 2544, LAKERS, seconds=1800)
    output = run("build", GAME, "--at", "2026-01-20 17:00", "--values")
    [recent] = [line for line in output.splitlines() if line.startswith("  B1  Recent minutes")]
    assert recent.endswith(", 1 table")
    assert '  B1 EntryChances by_rank[[1,"new"]].rate: ' in output
    # A feature with no table says nothing of tables.
    assert "  G1  Rest                        8 values, 2 missing\n" in output
