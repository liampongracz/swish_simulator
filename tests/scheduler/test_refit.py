"""The Monday refit: the week's fits are checked on the next game, and only fits that pass become
the active version."""

import pickle
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Runtime
from swish.db import refresh_working_copy, visit
from swish.features import read_registry, week_folder
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import projection_runs, queue, refit, request_runs
from swish.simulator.league import kept_rates
from swish.simulator.rates import stand_in
from tests.helpers import FakeClock
from tests.scheduler.run_helpers import EARLY, LATE, StandIns, at, game_day

# The game day is a Friday, and its week's Monday is December 14.
MONDAY = date(2026, 12, 14)


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return game_day(home)


def versions(runtime: Runtime) -> list[tuple[str, str]]:
    """Each version of the fits and its status, oldest first."""
    with visit(runtime.paths) as db:
        found = db.execute(
            "SELECT model_version_id, status FROM model.model_versions WHERE component = 'fitted_features'"
            " ORDER BY fitted_at, model_version_id"
        ).fetchall()
    return [(str(version), str(status)) for version, status in found]


def check(runtime: Runtime, pieces: StandIns) -> refit.Refit:
    return refit.refit(
        runtime, pieces.clock.now(), build=pieces.build, rates=pieces.rates, simulator=pieces.simulate
    )


def a_fit(runtime: Runtime, name: str = "a") -> Path:
    """Keep one fit for the week, as the morning update does."""
    feature_set = read_registry(runtime.settings.features).feature_set_id
    file = week_folder(runtime.paths, feature_set, MONDAY) / f"20261213.{name}.pickle"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(pickle.dumps((("key", name), {"rating": 1.5})))
    return file


def test_fits_that_hold_become_the_active_version(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(6, 30)))
    feature_set = read_registry(runtime.settings.features).feature_set_id
    version = refit.version_of(feature_set, MONDAY)
    a_fit(runtime, "a")
    a_fit(runtime, "b")

    done = check(runtime, pieces)

    # Checked on the next game to tip, built as known now and simulated a few hundred times.
    assert (done.monday, done.version, done.fits, done.game_id) == (MONDAY, version, 2, EARLY)
    assert pieces.built == [(EARLY, at(6, 30))] and pieces.simulated == [(EARLY, at(6, 30), None)]
    assert versions(runtime) == [(version, "active")]
    with visit(runtime.paths) as db:
        row = db.execute(
            "SELECT feature_set_id, train_end, params_path, json_extract_string(metrics, '$.checked_on')"
            " FROM model.model_versions WHERE model_version_id = ?",
            [version],
        ).fetchone()
        assert refit.active_version(db) == version
    assert row == (feature_set, date(2026, 12, 13), f"models/fitted_features/{feature_set}/20261214", EARLY)
    # No run is kept and no request is made by the check itself.
    assert not runtime.paths.runs.exists() or not any(runtime.paths.runs.iterdir())

    # A second check of the same week leaves the one row.
    check(runtime, pieces)
    assert versions(runtime) == [(version, "active")]


def test_the_league_is_counted_afresh_from_the_working_copy_after_the_visit(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(6, 30)))
    a_fit(runtime)
    refresh_working_copy(runtime.paths)

    check(runtime, pieces)

    assert pieces.counted == [(2025, "regular", True, str(runtime.paths.database_working_file))]


def test_rates_that_are_kept_are_read_with_no_database_opened(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = runtime.paths.league_rates_file(2025, "regular")
    file.parent.mkdir(parents=True)
    file.write_text(stand_in().written())
    # A stand-in is asked all the same.
    pieces = StandIns(FakeClock(at(10)))
    refit.league_rates(runtime.paths, pieces.rates, 2025)
    assert [season for season, *_ in pieces.counted] == [2025]

    for name in ("read_copy", "visit"):
        monkeypatch.setattr(refit, name, lambda *_: pytest.fail("A database was opened."))
    assert refit.league_rates(runtime.paths, kept_rates, 2025) == stand_in()


def test_the_database_is_free_while_the_weeks_fits_are_worked_out(runtime: Runtime) -> None:
    """On a Monday whose morning update had no game to build, the build fits the whole league."""
    pieces = StandIns(FakeClock(at(6, 30)))
    build = pieces.build

    def while_another_writes(db: duckdb.DuckDBPyConnection, *what: Any, **more: Any) -> Any:
        # The react lane reads a report meanwhile, and won't wait for the database.
        with visit(runtime.paths, timeout=0) as other:
            other.execute("UPDATE core.games SET season = season WHERE game_id = ?", [EARLY])
        return build(db, *what, **more)

    pieces.build = while_another_writes  # type: ignore[method-assign]
    a_fit(runtime)
    assert check(runtime, pieces).game_id == EARLY
    assert [status for _, status in versions(runtime)] == ["active"]
    assert not list(runtime.paths.db.glob("swish.snapshot.*"))


def test_a_new_weeks_fits_retire_the_last_weeks_and_every_game_run_is_run_again(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(6, 30)))
    with visit(runtime.paths) as db:
        db.execute(
            "INSERT INTO model.model_versions (model_version_id, component, status, fitted_at)"
            " VALUES ('ff_last_week', 'fitted_features', 'active', ?)",
            [at(6)],
        )
        # Both games were run with last week's fits, as by a check run by hand later in the day.
        for game in (EARLY, LATE):
            asked = queue.enqueue_news(db, game, queue.LINEUPS, at(6, 1))
            queue.finish(db, asked.request_id, queue.DONE, at(6, 2), run_id=f"run_{game}")
    # The react lane has seen the queue with last week's fits in use.
    request_runs.request(runtime.paths, runtime.settings, at(6, 29))

    done = check(runtime, pieces)

    assert versions(runtime) == [("ff_last_week", "retired"), (done.version, "active")]
    news = request_runs.request(runtime.paths, runtime.settings, at(6, 31)).news
    assert [(one.game_id, one.reason) for one in news] == [(EARLY, "model_version"), (LATE, "model_version")]


def test_fits_a_game_cant_be_built_with_are_not_made_active(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(6, 30)))
    pieces.unbuildable = {EARLY}
    with pytest.raises(refit.RefitError, match=f"The features of game {EARLY} can't be built"):
        check(runtime, pieces)
    assert versions(runtime) == []


def test_fits_whose_simulated_game_fails_the_run_checks_are_not_made_active(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(6, 30)))
    pieces.failing = {EARLY}
    with pytest.raises(refit.RefitError, match="fails the run checks: scoring"):
        check(runtime, pieces)
    assert versions(runtime) == []


def test_a_kept_fit_that_cant_be_read_fails_the_check(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(6, 30)))
    a_fit(runtime).write_bytes(b"half a file")
    with pytest.raises(refit.RefitError, match="can't be read"):
        check(runtime, pieces)
    assert versions(runtime) == []


def test_with_no_game_on_the_schedule_there_is_nothing_to_check(runtime: Runtime) -> None:
    pieces = StandIns(FakeClock(at(23, 30)))
    done = check(runtime, pieces)
    assert (done.version, done.game_id) == (None, None) and versions(runtime) == []


def test_a_run_made_after_the_check_is_no_longer_marked(runtime: Runtime) -> None:
    clock = FakeClock(at(6, 30))
    pieces = StandIns(clock)
    done = check(runtime, pieces)
    with visit(runtime.paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
    clock.time = at(10, 1)
    projection_runs.run_projections(
        runtime, clock, build=pieces.build, rates=pieces.rates, simulator=pieces.simulate
    )
    with visit(runtime.paths) as db:
        (kept,) = db.execute(
            "SELECT json_extract_string(model_versions, '$.fitted_features') FROM output.projection_runs"
        ).fetchone() or (None,)
    assert kept == done.version


def test_the_command_fails_and_says_why_when_the_check_does(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: FakeClock(at(6, 30)))
    # The game is on the schedule and no season before it is loaded, so there are no league rates
    # to count.
    failed = CliRunner().invoke(app, ["refit", "2026-12-14"], obj=runtime)
    assert failed.exit_code == 1
    assert failed.output.startswith("The league's rates of 2025 can't be counted: No regular game")
    assert versions(runtime) == []

    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: FakeClock(at(23, 30)))
    quiet = CliRunner().invoke(app, ["refit"], obj=runtime)
    assert (quiet.exit_code, quiet.output) == (
        0,
        "No game is on the schedule, so there was nothing to check the week's fits on.\n",
    )
