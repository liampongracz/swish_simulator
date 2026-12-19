"""The weekly tidy step: old job logs and exports go, and a sample of the archive is checked."""

import gzip
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, Saved
from swish.cli import app
from swish.common import Runtime
from swish.db import visit
from swish.pricer import store
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import tidy
from swish.simulator import RunRecord, files
from tests.archive.helpers import game_pull, json_reply
from tests.features.helpers import (
    BULLS,
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    ROCKETS,
    add_game,
    add_override,
    database,
)
from tests.helpers import FakeClock
from tests.pricer.helpers import played
from tests.scheduler.helpers import CHAIN, DAY, eastern, runtime_with

NOW = eastern(6, 30)
# The simulated games every run of these tests keeps.
SIMS = played(50)


@pytest.fixture
def runtime(home: Path, monkeypatch: pytest.MonkeyPatch) -> Runtime:
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: FakeClock(NOW))
    return runtime_with(home, CHAIN)


def logs_of(runtime: Runtime, days_ago: int) -> Path:
    folder = runtime.paths.logs / str(DAY - timedelta(days=days_ago))
    folder.mkdir(parents=True)
    (folder / "timed_pulls-1.log").write_text("a log\n")
    return folder


def test_job_logs_older_than_thirty_days_are_deleted_and_nothing_else_is(runtime: Runtime) -> None:
    today, month_old, older, oldest = (logs_of(runtime, days) for days in (0, 30, 31, 200))
    cron_log = runtime.paths.logs / "cron.log"
    cron_log.write_text("a line from cron\n")
    kept_folder = runtime.paths.logs / "notes"
    kept_folder.mkdir()
    for week in range(10):
        (runtime.paths.exports / str(DAY - timedelta(weeks=week))).mkdir()
    assert tidy.old_log_days(runtime, NOW) == [DAY - timedelta(days=200), DAY - timedelta(days=31)]

    done = tidy.tidy(runtime, NOW)

    assert (done.log_days_deleted, done.exports_deleted, done.files_checked, done.problems) == (2, 2, 0, [])
    assert today.is_dir() and month_old.is_dir() and not older.exists() and not oldest.exists()
    assert cron_log.is_file() and kept_folder.is_dir()
    assert len(list(runtime.paths.exports.iterdir())) == 8
    # A second run finds nothing left to do.
    assert tidy.tidy(runtime, NOW) == tidy.Tidied()


def test_the_command_fails_when_an_archive_file_no_longer_matches_its_hash(runtime: Runtime) -> None:
    archive = Archive(runtime.paths, FakeClock())
    saved = [
        archive.save(game_pull(endpoint), json_reply({"endpoint": endpoint}))
        for endpoint in ("playbyplayv3", "gamerotation")
    ]
    sound = CliRunner().invoke(app, ["tidy"], obj=runtime)
    assert (sound.exit_code, sound.output) == (
        0,
        "Deleted 0 days of old job logs and 0 old exports. Compared 2 archive files with their hashes.\n",
    )

    first = saved[0]
    assert isinstance(first, Saved)
    first.file.chmod(0o644)
    first.file.write_bytes(gzip.compress(b'{"edited": "by hand"}'))

    damaged = CliRunner().invoke(app, ["tidy"], obj=runtime)

    assert damaged.exit_code == 1
    assert "1 problems in the archive. `uv run swish live archive check` lists them." in damaged.output


def kept_run(
    runtime: Runtime, game_id: str, name: str, days_ago: float, *, label: str | None = None,
    run_type: str = "live", base_run_id: str | None = None,
) -> RunRecord:  # fmt: skip
    """Keep a run made this many days before the tidy step, and write its row as the pricer does."""
    run_at = NOW - timedelta(days=days_ago)
    record = RunRecord(
        run_id=f"{game_id}_{name}",
        game_id=game_id,
        run_type=run_type,
        cutoff_at=run_at,
        run_at=run_at,
        feature_set_id="fs_test",
        n_sims=SIMS.games,
        seed=1,
        stage="stint",
        context_hash="context",
        runtime_seconds=1.0,
        checks_passed=True,
        checks={},
        cutoff_label=label,
        base_run_id=base_run_id,
    )
    kept = files.read_record(files.keep(runtime.paths, replace(SIMS, game_id=game_id), record))
    with visit(runtime.paths) as db:
        store.write_run(db, runtime.paths, kept)
    return kept


def test_old_what_if_and_news_runs_are_deleted_and_the_scored_runs_are_kept(home: Path) -> None:
    paths = database(home)
    runtime = runtime_with(home, CHAIN)
    over, upcoming = "0022600201", "0022600202"
    add_game(paths, over, DAY - timedelta(days=3), KNICKS, CELTICS)
    add_game(paths, upcoming, DAY + timedelta(days=1), LAKERS, NUGGETS, status="scheduled", score=None)
    kept = {
        # The three scored runs of a game are kept for the season.
        "morning": kept_run(runtime, over, "morning", 3.9, label="morning"),
        "pre_tip": kept_run(runtime, over, "pre_tip", 3.5, label="pre_tip"),
        # A news run of the last two days, and a what-if run of the last week.
        "new_news": kept_run(runtime, upcoming, "new_news", 1.0),
        "new_what_if": kept_run(runtime, upcoming, "new_what_if", 6.0, run_type="what_if"),
        # A news run of a game still to tip that nothing has overtaken: it is what is current.
        "current": kept_run(runtime, "0022600203", "current", 2.5),
        # A news run a what-if run of the last week is compared with.
        "base": kept_run(runtime, over, "base", 3.7),
        "compared": kept_run(runtime, over, "compared", 3.6, run_type="what_if", base_run_id=f"{over}_base"),
    }
    add_game(paths, "0022600203", DAY + timedelta(days=2), BULLS, ROCKETS, status="scheduled", score=None)
    gone = {
        "old_news": kept_run(runtime, over, "old_news", 3.8),
        "overtaken": kept_run(runtime, upcoming, "overtaken", 2.5),
        "old_what_if": kept_run(runtime, upcoming, "old_what_if", 8.0, run_type="what_if"),
    }
    add_override(paths, NOW - timedelta(days=8), 1628973, 0.0, draft=True)
    add_override(paths, NOW - timedelta(days=2), 1628973, 0.5, draft=True)
    saved = add_override(paths, NOW - timedelta(days=30), 1628973, 1.0)
    # A folder that isn't a run is left alone.
    stray = runtime.paths.runs / over / "notes"
    stray.mkdir()

    done = tidy.tidy(runtime, NOW)

    assert (done.runs_deleted, done.drafts_deleted) == (3, 1)
    for record in kept.values():
        assert runtime.paths.run_folder(record.game_id, record.run_id).is_dir(), record.run_id
    for record in gone.values():
        assert not runtime.paths.run_folder(record.game_id, record.run_id).exists(), record.run_id
    assert stray.is_dir()
    with visit(paths) as db:
        without_games = db.execute(
            "SELECT run_id FROM output.projection_runs WHERE sims_path IS NULL ORDER BY run_id"
        ).fetchall()
        overrides = db.execute("SELECT override_id, is_draft FROM model.overrides ORDER BY 1").fetchall()
    # A deleted run keeps its row, which no longer names a folder.
    assert [run_id for (run_id,) in without_games] == sorted(record.run_id for record in gone.values())
    assert overrides == [(2, True), (saved, False)]
    # A second run finds nothing left to do.
    again = tidy.tidy(runtime, NOW)
    assert (again.runs_deleted, again.drafts_deleted) == (0, 0)


def test_the_command_says_what_it_deleted_of_the_runs(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: FakeClock(NOW))
    paths = database(home)
    runtime = runtime_with(home, CHAIN)
    add_game(paths, "0022600201", DAY - timedelta(days=3), KNICKS, CELTICS)
    kept_run(runtime, "0022600201", "old_news", 3.8)

    done = CliRunner().invoke(app, ["tidy"], obj=runtime)

    assert done.exit_code == 0, done.output
    assert "Deleted 1 old what-if and news runs and 0 old draft overrides." in done.output
    assert not (runtime.paths.runs / "0022600201").exists()
