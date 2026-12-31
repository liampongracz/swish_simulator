"""The check finds a file that has changed, lost its companion or lost its file."""

import gzip
import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from swish.archive import Archive, Saved, check_files
from tests.archive.helpers import game_pull, json_reply
from tests.helpers import FakeClock, repo_paths


def three_files(home: Path) -> list[Saved]:
    archive = Archive(repo_paths(home), FakeClock())
    results = [
        archive.save(game_pull(endpoint), json_reply({"endpoint": endpoint}))
        for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3")
    ]
    return [result for result in results if isinstance(result, Saved)]


def test_a_sound_archive_passes(home: Path) -> None:
    three_files(home)
    report = check_files(repo_paths(home), sample=None)
    assert (report.files, report.hashed, report.problems, report.notes) == (3, 3, [], [])
    assert check_files(repo_paths(home), sample=2, seed=1).hashed == 2


def test_an_empty_archive_passes(home: Path) -> None:
    assert check_files(repo_paths(home)).problems == []


def test_a_changed_file_fails_its_hash(home: Path) -> None:
    first, second, _ = three_files(home)
    first.file.chmod(0o644)
    first.file.write_bytes(gzip.compress(b'{"edited": "by hand"}'))
    second.file.chmod(0o644)
    second.file.write_bytes(b"not gzip at all")
    report = check_files(repo_paths(home), sample=None)
    assert len(report.problems) == 2
    assert "no longer matches the hash" in report.problems[1]
    assert "damaged and can't be unzipped" in report.problems[0]


def test_a_missing_file_and_a_damaged_companion_are_problems(home: Path) -> None:
    first, second, _ = three_files(home)
    first.file.unlink()
    second.companion_file.chmod(0o644)
    second.companion_file.write_text("{ not json")
    report = check_files(repo_paths(home), sample=None)
    assert len(report.problems) == 2
    assert any("the file is missing, though its companion is there" in problem for problem in report.problems)
    assert any("can't be read" in problem for problem in report.problems)


def test_leftovers_are_noted_and_are_not_problems(home: Path) -> None:
    paths = repo_paths(home)
    first, *_ = three_files(home)
    # A file with no companion: a save stopped between its two links, or a file unzipped in place.
    (first.file.parent / "BOS-at-PHI_0022500123_20251119T110512Z.json").write_text("{}")
    (first.file.parent / ".DS_Store").write_bytes(b"")
    stale = paths.archive_staging / "killed.data"
    stale.write_bytes(b"half")
    long_ago = time.time() - 7200
    os.utime(stale, (long_ago, long_ago))
    report = check_files(paths, sample=None)
    assert report.problems == []
    assert len(report.notes) == 2
    assert "has no companion file" in report.notes[0]
    assert "1 unfinished file(s) in _staging" in report.notes[1]


def test_a_staged_file_that_goes_as_it_is_looked_at_is_no_matter(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    three_files(home)
    stale = paths.archive_staging / "killed.data"
    stale.write_bytes(b"half")
    long_ago = time.time() - 7200
    os.utime(stale, (long_ago, long_ago))
    listed = Path.iterdir

    def with_one_just_gone(folder: Path) -> Iterator[Path]:
        # What a collector saving at the same moment does: the file is listed, and then it is gone.
        yield folder / "just-saved.data"
        yield from listed(folder)

    monkeypatch.setattr(Path, "iterdir", with_one_just_gone)
    report = check_files(paths, sample=None)
    assert report.problems == []
    assert [note.split(",")[0] for note in report.notes] == ["1 unfinished file(s) in _staging"]
