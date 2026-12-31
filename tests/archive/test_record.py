"""Dev reads the live archive, which is the archive of record, and keeps its own only as scratch."""

import hashlib
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, companion_files, load_pending, sync
from swish.archive.errors import ArchiveError
from swish.archive.manifest import forget_all
from swish.cli import app
from swish.common import Environment, Paths
from swish.db import migrate, visit
from tests.archive.helpers import game_pull, json_reply
from tests.helpers import FakeClock, repo_paths


def snapshot(folder: Path) -> dict[str, tuple[str, float]]:
    found: dict[str, tuple[str, float]] = {}
    for root, _folders, names in os.walk(folder):
        for name in names:
            file = Path(root, name)
            found[file.relative_to(folder).as_posix()] = (
                hashlib.sha256(file.read_bytes()).hexdigest(),
                file.stat().st_mtime,
            )
    return found


def both(home: Path) -> tuple[Paths, Paths]:
    """A live archive with two box scores and a dev archive with one file of its own, and dev's database."""
    clock = FakeClock()
    live = repo_paths(home, Environment.LIVE)
    for endpoint in ("playbyplayv3", "boxscoretraditionalv3"):
        Archive(live, clock).save(game_pull(endpoint), json_reply({"endpoint": endpoint}))
        clock.advance(5)
    dev = repo_paths(home, Environment.DEV)
    Archive(dev, clock).save(game_pull("gamerotation"), json_reply({"tried": "in dev"}))
    migrate(dev)
    return live, dev


def rows(paths: Paths) -> list[tuple[int, str]]:
    with visit(paths) as db:
        return [
            (int(i), str(p)) for i, p in db.execute("SELECT file_id, path FROM ops.source_files").fetchall()
        ]


def test_the_archive_of_record_is_live_s_and_dev_reads_it_without_writing(home: Path) -> None:
    live, dev = both(home)
    assert live.of_record() is live and live.keeps_the_record
    record = dev.of_record()
    assert record.archive == live.archive and record.read_only
    assert not dev.keeps_the_record
    test = repo_paths(home)
    assert test.of_record() is test


def test_a_scratch_file_never_goes_into_dev_s_manifest(home: Path) -> None:
    _live, dev = both(home)
    assert not dev.archive_pending.is_dir() or not any(dev.archive_pending.iterdir())
    assert load_pending(dev) == 0
    assert rows(dev) == []


def test_sync_in_dev_lists_the_live_archive_and_leaves_it_as_it_was(home: Path) -> None:
    live, dev = both(home)
    before = snapshot(live.archive)

    report = sync(dev)

    assert report.added == 2 and not report.problems
    assert len(rows(dev)) == 2
    assert {path.split("/")[2] for _, path in rows(dev)} == {"playbyplayv3", "boxscoretraditionalv3"}
    # Live's work list and counter are live's own: dev's sync left them as they were.
    assert snapshot(live.archive) == before


def test_a_dev_manifest_from_before_is_named_and_rebuilt(home: Path) -> None:
    live, dev = both(home)
    with visit(dev) as db:
        db.execute(
            "INSERT INTO ops.source_files (file_id, source, endpoint, fetched_at, path, content_hash) "
            "VALUES (1, 'nba_stats', 'gamerotation', now(), 'archive/old/path.json.gz', 'sha256:x')"
        )

    first = sync(dev)
    assert first.added == 1
    assert first.problems and "--rebuild" in first.problems[-1]

    assert forget_all(dev) == 2
    assert rows(dev) == []
    again = sync(dev)
    assert again.added == 2 and not again.problems
    with pytest.raises(ArchiveError, match="never emptied"):
        forget_all(live)


def test_the_archive_commands_in_dev_look_at_live_unless_asked_for_scratch(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live, dev = both(home)
    monkeypatch.setenv("SWISH_ENV", "dev")
    runner = CliRunner()

    status = runner.invoke(app, ["archive", "status"])
    assert status.exit_code == 0, status.output
    assert "the archive of record, read from dev" in status.output
    assert "files        2 kept" in status.output
    # How many of live's files wait is about live's database, and the rows are those of dev's.
    assert "manifest     0 rows in this database. `swish archive sync` catches it up" in status.output
    assert "waiting" not in status.output

    # A scratch archive has no manifest, so a job that has dev's database isn't waited for.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("swish.archive.cli.visit", None)
        scratch = runner.invoke(app, ["archive", "status", "--scratch"])
    assert scratch.exit_code == 0, scratch.output
    assert "dev's scratch archive, which is never parsed" in scratch.output
    assert "files        1 kept" in scratch.output
    assert "manifest     none: a scratch archive's files are never listed" in scratch.output

    listed = runner.invoke(app, ["archive", "ls"])
    assert "playbyplayv3" in listed.output and "gamerotation" not in listed.output
    assert "gamerotation" in runner.invoke(app, ["archive", "ls", "--scratch"]).output

    synced = runner.invoke(app, ["archive", "sync"])
    assert synced.exit_code == 0, synced.output
    shown = runner.invoke(app, ["archive", "show", "1", "--meta"])
    assert shown.exit_code == 0, shown.output
    assert "data/live/archive" in shown.output

    # A path to a file of dev's own isn't answered with the live file at the same place.
    [own] = [file for file in companion_files(dev) if "gamerotation" in file.parts]
    refused = runner.invoke(app, ["archive", "show", str(own)])
    assert refused.exit_code == 1
    assert "It is in dev's own, which `--scratch` looks in." in str(refused.exception)
    assert runner.invoke(app, ["archive", "show", str(own), "--scratch"]).exit_code == 0

    checked = runner.invoke(app, ["archive", "check", "--all"])
    assert checked.exit_code == 0, checked.output
    assert "Nothing is wrong." in checked.output
