"""The views the UI's pages read: the slate, a run's edges with their words, and every book's price."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import Paths
from swish.db import visit
from swish.pricer.model import Model
from swish.pricer.price import price_run
from swish.pricer.store import write_run
from swish.simulator import files
from swish.simulator.record import RunRecord
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_injury_row,
    add_override,
    add_player,
    add_roster_spell,
    batch,
    database,
    eastern,
)
from tests.pricer.helpers import MARKETS, MODEL_ALONE, US_BOOKS, played, two_sided, write_snapshot

DAY = date(2025, 12, 5)
GAME, LATE_GAME, NEXT_DAY = "0022500401", "0022500402", "0022500409"
TIP = eastern(DAY, 19, 30)
STAR = 101


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, "0022500390", date(2025, 12, 4), CELTICS, NUGGETS)
        add_game(paths, GAME, DAY, KNICKS, CELTICS, score=(101, 109))
        add_game(paths, LATE_GAME, DAY, LAKERS, NUGGETS, status="scheduled", tip_hour=22)
        add_game(paths, NEXT_DAY, date(2025, 12, 6), CELTICS, LAKERS, status="scheduled")
        add_player(paths, STAR)
        add_roster_spell(paths, STAR, CELTICS, eastern(date(2025, 10, 1), 12))
    return paths


def record(run_id: str, minutes: int, game_id: str = GAME, **change: Any) -> RunRecord:
    """A run made some minutes after 5 PM on the day."""
    at = eastern(DAY, 17) + timedelta(minutes=minutes)
    made = RunRecord(
        run_id=run_id, game_id=game_id, run_type="live", cutoff_at=at, run_at=at, feature_set_id="fs",
        n_sims=100, seed=1, stage="stint", context_hash="c", runtime_seconds=1.0, checks_passed=True,
        checks={},
    )  # fmt: skip
    return replace(made, **change)


def dicts(db: duckdb.DuckDBPyConnection, statement: str, parameters: list[Any]) -> list[dict[str, Any]]:
    found = db.execute(statement, parameters)
    names = [column[0] for column in found.description]
    return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


def slate(paths: Paths, day: date = DAY) -> dict[str, dict[str, Any]]:
    with visit(paths) as db:
        rows = dicts(db, "SELECT * FROM api.slate_games WHERE game_date = ? ORDER BY game_id", [day])
    assert len({row["game_id"] for row in rows}) == len(rows)
    return {row["game_id"]: row for row in rows}


def test_the_slate_has_a_row_for_each_game_with_or_without_a_run(paths: Paths) -> None:
    found = slate(paths)
    assert list(found) == [GAME, LATE_GAME]
    game = found[GAME]
    assert (game["away_abbreviation"], game["home_abbreviation"]) == ("NYK", "BOS")
    assert (game["away_name"], game["home_name"]) == ("New York Knicks", "Boston Celtics")
    assert (game["away_score"], game["home_score"], game["status"]) == (101, 109, "final")
    assert game["venue_city"] == "Boston" and game["tip_at"] == TIP
    assert (game["home_rest_days"], game["home_is_back_to_back"]) == (1, True)
    late = found[LATE_GAME]
    assert (late["status"], late["home_score"]) == ("scheduled", None)
    for name in ("newest_run_id", "run_id", "sims_path", "injury_report_at"):
        assert game[name] is None and late[name] is None
    assert (late["overrides_in_force"], late["players_out"]) == (0, 0)


def test_the_slate_names_the_newest_run_and_the_newest_that_can_be_shown(paths: Paths) -> None:
    with visit(paths) as db:
        for one in (
            record("first", 0, cutoff_label="afternoon"),
            record("good", 30, override_ids=(4, 7), stale_inputs={"features": "Late."}, sims_path="/r/good"),
            record("broken", 60, checks_passed=False),
            # Neither of these is ever the game's current projection.
            record("shadow", 90, run_type="shadow", base_run_id="first", cutoff_label="afternoon"),
            record("what_if", 95, run_type="what_if", base_run_id="first"),
            record("only_broken", 5, game_id=LATE_GAME, checks_passed=False),
        ):
            write_run(db, paths, one)
    found = slate(paths)
    game, late = found[GAME], found[LATE_GAME]
    assert (game["newest_run_id"], game["newest_run_passed"]) == ("broken", False)
    assert (game["run_id"], game["cutoff_label"], game["n_sims"]) == ("good", None, 100)
    assert game["override_ids"] == [4, 7] and "Late." in game["stale_inputs"]
    assert game["sims_path"] == "/r/good" and game["run_at"] == eastern(DAY, 17, 30)
    assert (late["newest_run_id"], late["newest_run_passed"], late["run_id"]) == ("only_broken", False, None)


def test_the_slate_counts_the_news_as_it_stood_at_the_tip_of_a_game_that_has_tipped(paths: Paths) -> None:
    noon, five = eastern(DAY, 12), eastern(DAY, 17)
    with batch(paths):
        # The noon report has two of the Knicks. The one at five no longer lists any player of this
        # game, only one of the other's, and the one after the tip is too late to have been news.
        add_injury_row(paths, noon, GAME, KNICKS, "Brunson, Jalen", "out")
        add_injury_row(paths, noon, GAME, KNICKS, "Hart, Josh", "questionable")
        add_injury_row(paths, five, LATE_GAME, LAKERS, "James, LeBron", "doubtful")
        add_injury_row(paths, TIP + timedelta(minutes=30), GAME, KNICKS, "Hart, Josh", "out")
        # In force at the tip: one for the game, which ends at the tip, and a note. Not in force: one
        # withdrawn, a draft, and one entered once the game was on.
        add_override(paths, noon, STAR, 0.4, game_id=GAME, expires_at=TIP)
        add_override(paths, noon, None, None, team_id=CELTICS, text="Rest.", game_id=GAME, expires_at=TIP,
                     kind="note")  # fmt: skip
        add_override(paths, noon, STAR, 20.0, game_id=GAME, expires_at=TIP, withdrawn_at=five,
                     kind="minutes_cap")  # fmt: skip
        add_override(paths, noon, STAR, 30.0, game_id=GAME, expires_at=TIP, draft=True, kind="minutes_target")
        add_override(paths, TIP + timedelta(minutes=5), STAR, 1.0, expires_at=eastern(date(2025, 12, 12), 12))
    found = slate(paths)
    news = (
        "overrides_in_force",
        "injury_report_at",
        "players_out",
        "players_doubtful",
        "players_questionable",
    )
    assert tuple(found[GAME][name] for name in news) == (2, five, 0, 0, 0)
    later = TIP + timedelta(minutes=30)
    assert tuple(found[LATE_GAME][name] for name in news) == (0, later, 0, 0, 0)
    # The entry made during the game is for his next one.
    assert slate(paths, date(2025, 12, 6))[NEXT_DAY]["overrides_in_force"] == 1


@pytest.fixture
def priced(paths: Paths) -> Paths:
    """The game simulated once for the afternoon and priced against the two pulls made for it."""
    sims = replace(played(200), game_id=GAME)
    made = record("priced", 0, cutoff_label="afternoon", n_sims=200)
    files.keep(paths, sims, made)
    model = Model(sims)
    slot = eastern(DAY, 17, 15)
    total, points = model.fair(MARKETS["totals"]), model.fair(MARKETS["player_points"], STAR)
    assert total is not None and points is not None
    with visit(paths) as db:
        lines = two_sided("totals", total, -110, -110, US_BOOKS[:4], snapshot_id=1)
        write_snapshot(db, 1, lines, slot, label="afternoon", game_id=GAME)
        props = two_sided("player_points", points, -115, -105, US_BOOKS[:4], player_id=STAR, snapshot_id=2)
        write_snapshot(db, 2, props, slot, "props", "afternoon", game_id=GAME)
        price_run(db, paths, MODEL_ALONE, sims, files.read_record(paths.run_folder(GAME, "priced")), slot)
    return paths


def test_a_runs_edges_come_with_their_words_whatever_became_of_the_game(priced: Paths) -> None:
    with visit(priced) as db:
        rows = dicts(
            db, "SELECT * FROM api.run_edges WHERE run_id = ? ORDER BY market_key, outcome", ["priced"]
        )
        stored = dicts(
            db, "SELECT * FROM output.market_edges WHERE run_id = ? ORDER BY market_key, outcome", ["priced"]
        )
        # The game is over, so the view of the games to come has none of them.
        assert db.execute("SELECT count(*) FROM api.latest_edges").fetchall() == [(0,)]
    assert len(rows) == len(stored) == 4
    for row, edge in zip(rows, stored, strict=True):
        assert {name: row[name] for name in edge} == edge
        assert (row["game_id"], row["run_type"], row["cutoff_label"]) == (GAME, "live", "afternoon")
        assert row["slot_at"] == eastern(DAY, 17, 15) < row["snapshot_at"]
        assert (row["n_books"], row["is_thin"], row["is_one_sided"]) == (4, False, False)
    over, _, total_over, _ = rows
    assert (over["scope"], over["stat_name"], over["player_name"]) == ("player", "points", f"Player {STAR}")
    assert (over["market_set"], over["collect_group"]) == ("props", "props_standard")
    assert (total_over["scope"], total_over["player_name"]) == ("game", None)
    with visit(priced) as db:
        [(name,)] = db.execute(
            "SELECT name FROM market.books WHERE book_key = ?", [over["best_book_key"]]
        ).fetchall()
    assert over["best_book_name"] == name


def test_every_books_price_in_a_snapshot_is_listed_with_what_is_known_of_the_book(priced: Paths) -> None:
    with visit(priced) as db:
        db.execute("UPDATE market.books SET is_sharp = TRUE WHERE book_key = ?", [US_BOOKS[0]])
        rows = dicts(
            db,
            "SELECT * FROM api.snapshot_quotes WHERE snapshot_id = 2 AND outcome = 'over' ORDER BY book_key",
            [],
        )
        names = dict(db.execute("SELECT book_key, name FROM market.books").fetchall())
    assert [row["book_key"] for row in rows] == sorted(US_BOOKS[:4])
    for row in rows:
        assert row["game_id"] == GAME and row["player_id"] == STAR and row["price_american"] == -115
        assert row["book_name"] == names[row["book_key"]]
        assert row["is_bettable"] and row["is_active"]
        assert row["is_sharp"] == (row["book_key"] == US_BOOKS[0])


def test_the_views_can_be_read_on_a_read_only_connection(priced: Paths) -> None:
    with duckdb.connect(str(priced.database_file), read_only=True) as db:
        for view in ("slate_games", "run_edges", "snapshot_quotes", "latest_edges"):
            db.execute(f"SELECT * FROM api.{view}").fetchall()
