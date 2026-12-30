"""Asking for a run, as the scheduler, the overrides and the UI all do it."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from swish.db import run_queue, transaction, visit
from tests.helpers import seeded_database

GAME = "0022500401"
NOW = datetime(2025, 12, 5, 17, tzinfo=UTC)


def rows(db: duckdb.DuckDBPyConnection) -> list[tuple[object, ...]]:
    return db.execute(
        "SELECT request_id, kind, reason, requested_by, status, message FROM ops.run_requests "
        "ORDER BY request_id"
    ).fetchall()


def test_a_newer_request_takes_the_place_of_the_one_waiting(home: Path) -> None:
    with visit(seeded_database(home)) as db:
        run_queue.enqueue_news(db, GAME, run_queue.INJURY_REPORT, NOW)
        asked = run_queue.enqueue_news(
            db, GAME, run_queue.MANUAL, NOW + timedelta(minutes=1), requested_by=run_queue.UI
        )
        assert rows(db) == [
            (
                1,
                "news",
                "injury_report",
                "scheduler",
                "replaced",
                "A newer request, for manual, took its place.",
            ),
            (2, "news", "manual", "ui", "waiting", None),
        ]
    assert asked.request_id == 2 and asked.cutoff_at == asked.due_at == NOW + timedelta(minutes=1)
    assert asked.words == f"the news run of game {GAME}, for manual"


def test_a_request_added_in_the_callers_transaction_goes_with_it(home: Path) -> None:
    """An override and the runs it asks for are saved together or not at all."""
    with visit(seeded_database(home)) as db:
        with pytest.raises(ZeroDivisionError), transaction(db):
            run_queue.add_news(db, GAME, run_queue.OVERRIDE, NOW, run_queue.UI)
            raise ZeroDivisionError
        assert rows(db) == []
        with transaction(db):
            run_queue.add_news(db, GAME, run_queue.OVERRIDE, NOW, run_queue.UI)
        assert rows(db) == [(1, "news", "override", "ui", "waiting", None)]


def test_what_if_requests_name_their_run_and_changes_and_none_takes_anothers_place(home: Path) -> None:
    cutoff = NOW - timedelta(hours=2)
    with visit(seeded_database(home)) as db:
        run_queue.enqueue_news(db, GAME, run_queue.MANUAL, NOW)
        first = run_queue.enqueue_what_if(db, GAME, "run_1", cutoff, [3, 4], NOW)
        with transaction(db):
            second = run_queue.add_what_if(db, GAME, "run_1", cutoff, [5], NOW)
        kept = db.execute(
            """
            SELECT kind, reason, cutoff_at, due_at, requested_by, override_ids, base_run_id, status
            FROM ops.run_requests ORDER BY request_id
            """
        ).fetchall()
    assert first.override_ids == (3, 4) and second.base_run_id == "run_1"
    assert first.words == f"the what-if run of game {GAME}"
    assert kept[0][5:] == (None, None, "waiting")
    assert kept[1:] == [
        ("what_if", None, cutoff, NOW, "ui", [3, 4], "run_1", "waiting"),
        ("what_if", None, cutoff, NOW, "ui", [5], "run_1", "waiting"),
    ]
