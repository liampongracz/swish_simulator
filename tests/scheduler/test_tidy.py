"""The weekly tidy step: old job logs and exports go, and a sample of the archive is checked."""

import gzip
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, Saved
from swish.cli import app
from swish.common import Runtime
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import tidy
from tests.archive.helpers import game_pull, json_reply
from tests.helpers import FakeClock
from tests.scheduler.helpers import CHAIN, DAY, eastern, runtime_with

NOW = eastern(6, 30)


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
