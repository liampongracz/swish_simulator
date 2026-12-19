"""The batch the feature tests put their rows in with leaves the database as the helpers alone do."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import duckdb
import pytest

from swish.common import Paths
from swish.db import DatabaseError, visit
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_player_game,
    batch,
    database,
)

TABLES = ("core.games", "core.team_games", "core.player_games")


def a_week(paths: Paths) -> None:
    """Four games: the Lakers play on two nights running and cross the country, and Denver's game
    between is postponed."""
    add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
    add_game(paths, "0022500605", date(2026, 1, 18), LAKERS, CELTICS)
    add_game(paths, "0022500608", date(2026, 1, 18), KNICKS, NUGGETS, status="postponed")
    add_game(paths, "0022500615", date(2026, 1, 20), LAKERS, NUGGETS, status="scheduled")
    for player_id in (11, 12, 13):
        add_player_game(paths, "0022500601", player_id, LAKERS)


def rows(paths: Paths) -> dict[str, list[tuple[object, ...]]]:
    with visit(paths) as db:
        return {table: db.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall() for table in TABLES}


def test_a_batch_leaves_every_row_as_the_helpers_alone_would(tmp_path: Path) -> None:
    alone, batched = database(tmp_path / "alone" / "NBA_SIM"), database(tmp_path / "batched" / "NBA_SIM")
    a_week(alone)
    with batch(batched):
        a_week(batched)
    assert rows(batched) == rows(alone)
    # The rest and the travel were worked out, from all four games together.
    with visit(batched) as db:
        rest = db.execute(
            "SELECT game_id, rest_days, is_back_to_back, travel_miles > 0 FROM core.team_games "
            "WHERE team_id = ? ORDER BY game_id",
            [LAKERS],
        ).fetchall()
    assert rest == [
        ("0022500601", None, None, None),
        ("0022500605", 1, True, True),
        ("0022500615", 2, False, True),
    ]


def test_a_batch_inside_a_batch_is_part_of_the_outer_one(home: Path) -> None:
    paths = database(home)
    with batch(paths):
        with batch(paths):
            add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
        # The inner one has ended and the outer one still holds the database.
        add_game(paths, "0022500605", date(2026, 1, 18), LAKERS, CELTICS)
    assert len(rows(paths)["core.games"]) == 2


def test_a_visit_inside_a_batch_is_refused(home: Path) -> None:
    paths = database(home)
    with batch(paths), pytest.raises(DatabaseError, match="already open in this program"), visit(paths):
        pass


def test_a_batch_that_fails_keeps_none_of_its_rows(home: Path) -> None:
    paths = database(home)
    with pytest.raises(RuntimeError, match="stopped"), batch(paths):
        add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
        raise RuntimeError("stopped")
    assert rows(paths)["core.games"] == []
    # The database is free again, and the next helper opens it for itself.
    add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
    assert len(rows(paths)["core.games"]) == 1


def test_an_error_caught_inside_a_batch_keeps_the_rows_put_in_before_it(home: Path) -> None:
    # An inner batch is no transaction of its own, so nothing is undone where it ends.
    paths = database(home)
    with batch(paths):
        with pytest.raises(RuntimeError, match="stopped"), batch(paths):
            add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
            raise RuntimeError("stopped")
        add_game(paths, "0022500605", date(2026, 1, 18), LAKERS, CELTICS)
    assert [row[0] for row in rows(paths)["core.games"]] == ["0022500601", "0022500605"]


def test_a_row_the_database_refuses_ends_the_whole_batch(home: Path) -> None:
    paths = database(home)
    with pytest.raises(duckdb.Error), batch(paths):
        add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
        with pytest.raises(duckdb.ConstraintException):
            # The same game again.
            add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
        add_game(paths, "0022500605", date(2026, 1, 18), LAKERS, CELTICS)
    assert rows(paths)["core.games"] == []


def test_a_batch_is_found_by_another_spelling_of_the_same_path(home: Path) -> None:
    paths = database(home)
    link = home.with_name("link")
    link.symlink_to(home, target_is_directory=True)
    other = replace(paths, home=link)
    assert other.database_file != paths.database_file
    with batch(paths):
        # Through the link the helper joins the open batch. On its own it would be refused a visit.
        add_game(other, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
    assert len(rows(paths)["core.games"]) == 1
