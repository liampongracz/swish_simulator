"""How the pages reach the database: short visits, an answer kept for 30 seconds, the last answer when
the database is busy, and history from the working copy."""

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import duckdb
import pytest
import streamlit as st

from swish.common import Environment, Paths, read_checkout
from swish.common.paths import LIVE_COPY
from swish.db import DatabaseBusyError, DatabaseError, read_copy, refresh_working_copy, visit
from swish.db.connection import take_turn
from swish.ui import data
from tests.helpers import git, make_paths, repo_paths, seeded_database
from tests.ui.helpers import MINUTE, NOW


def teams(db: duckdb.DuckDBPyConnection, *leaving_out: int) -> int:
    """How many teams there are, as a query of a page."""
    [(found,)] = db.execute(
        "SELECT count(*) FROM ref.teams WHERE team_id NOT IN (SELECT unnest(?))", [list(leaving_out)]
    ).fetchall()
    return int(found)


CELTICS = 1610612738


def remove_the_celtics(paths: Paths) -> None:
    with visit(paths) as db:
        db.execute("DELETE FROM ref.teams WHERE team_id = ?", [CELTICS])


@contextmanager
def busy(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """While this lasts another program has the database, and a page waits a moment for it and no more."""
    monkeypatch.setattr(data, "WAIT_SECONDS", 0.05)
    taken, done = threading.Event(), threading.Event()

    def hold() -> None:
        with take_turn(paths.database_lock_file):
            taken.set()
            done.wait(30)

    other = threading.Thread(target=hold)
    other.start()
    assert taken.wait(10)
    try:
        yield
    finally:
        done.set()
        other.join()


def test_an_answer_is_kept_so_a_page_drawn_again_makes_no_second_visit(home: Path) -> None:
    paths = seeded_database(home)
    assert data.live_query(paths, teams).value == 30
    remove_the_celtics(paths)
    assert data.live_query(paths, teams).value == 30
    # Another question, and another database, have answers of their own.
    assert data.live_query(paths, teams, CELTICS).value == 29
    assert data.live_query(seeded_database(home.parent / "another"), teams).value == 30
    # What Streamlit does once the 30 seconds are over.
    st.cache_data.clear()
    assert data.live_query(paths, teams).value == 29


def test_a_busy_database_gives_the_last_answer_with_its_time(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seeded_database(home)
    first = data.live_query(paths, teams)
    assert (first.value, first.read_at, first.busy) == (30, NOW, False)
    remove_the_celtics(paths)
    st.cache_data.clear()
    monkeypatch.setattr(data, "now", lambda: NOW + MINUTE)
    with busy(paths, monkeypatch):
        old = data.live_query(paths, teams)
        assert (old.value, old.read_at, old.busy) == (30, NOW, True)
        with pytest.raises(DatabaseBusyError):
            data.live_query(paths, teams, CELTICS)
    # A busy moment isn't kept: the next look asks again.
    fresh = data.live_query(paths, teams)
    assert (fresh.value, fresh.read_at, fresh.busy) == (29, NOW + MINUTE, False)


def test_a_missing_database_is_said_and_not_made(home: Path) -> None:
    paths = repo_paths(home)
    with pytest.raises(DatabaseError, match=r"There is no test database at .* yet\. Run `swish db migrate`"):
        data.live_query(paths, teams)
    assert not paths.database_file.exists()


def test_history_comes_from_the_working_copy_until_the_copy_is_made_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seeded_database(home)
    # Before there is a copy, the live database answers.
    assert data.history_query(paths, teams).value == 30
    copy = refresh_working_copy(paths)
    os.utime(copy, (NOW.timestamp(), NOW.timestamp()))
    remove_the_celtics(paths)
    st.cache_data.clear()
    with busy(paths, monkeypatch):
        answer = data.history_query(paths, teams)
    assert (answer.value, answer.read_at, answer.busy) == (30, NOW, False)
    os.utime(refresh_working_copy(paths), (NOW.timestamp() + 60, NOW.timestamp() + 60))
    answer = data.history_query(paths, teams)
    assert (answer.value, answer.read_at) == (29, NOW + MINUTE)


def test_an_answer_from_an_older_copy_is_not_kept_as_the_new_ones(home: Path) -> None:
    """While one page still reads the old copy, DuckDB gives the next page that copy too."""
    paths = seeded_database(home)
    os.utime(refresh_working_copy(paths), (NOW.timestamp(), NOW.timestamp()))
    remove_the_celtics(paths)
    with read_copy(paths):
        os.utime(refresh_working_copy(paths), (NOW.timestamp() + 60, NOW.timestamp() + 60))
        old = data.history_query(paths, teams)
        assert (old.value, old.read_at) == (30, NOW)
    fresh = data.history_query(paths, teams)
    assert (fresh.value, fresh.read_at) == (29, NOW + MINUTE)


def test_only_so_many_last_answers_are_kept() -> None:
    kept = data.LastAnswers(most=2)
    for name in ("a", "b", "a", "c"):
        kept.keep((name,), data.Answer(name, NOW))
    assert kept.get(("b",)) is None
    assert [kept.get((name,)) for name in ("a", "c")] == [data.Answer("a", NOW), data.Answer("c", NOW)]


def test_the_app_sees_that_a_deploy_has_moved_the_live_copy(home: Path, live_copy: Path) -> None:
    live = make_paths(home, Environment.LIVE, LIVE_COPY)
    runtime = replace(data.runtime(), paths=live, checkout=read_checkout(live))
    assert not data.moved(runtime)
    git(live_copy, "commit", "--quiet", "--allow-empty", "-m", "the next deploy")
    # The live copy is looked at once a minute.
    assert not data.moved(runtime)
    st.cache_data.clear()
    assert data.moved(runtime)
    # In dev a commit is made in the checkout that runs, and nobody has to start the app again.
    assert not data.moved(replace(runtime, paths=make_paths(home, Environment.DEV, LIVE_COPY)))


def test_the_app_starts_with_the_settings_and_tells_no_deploy_that_it_runs(home: Path) -> None:
    repo_paths(home)
    runtime = data.runtime()
    assert runtime.paths.home == home and data.runtime() is runtime
    assert not runtime.paths.running.exists()
    assert not data.moved(runtime)
