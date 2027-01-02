"""Where the parsers stand: the small file of what couldn't be read lately, which two programs write."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import Environment, Paths
from swish.parsers import standing
from swish.parsers.standing import FailedFiles
from tests.helpers import make_paths

NOW = datetime(2026, 11, 19, 17, 0, tzinfo=UTC)
MORNING = FailedFiles("box_scores", 2, "archive/nba_stats/boxscoresummaryv3/x.json", None)
MINUTE = FailedFiles("injury_reports", 1, "archive/nba_injury/injury_report/y.pdf", "No header.")


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return make_paths(tmp_path, Environment.TEST)


def test_the_files_that_failed_are_read_back_as_they_were_kept(paths: Paths) -> None:
    assert standing.read_failures(paths) == []

    standing.keep_failures(paths, [MORNING, MINUTE], NOW)

    assert standing.read_failures(paths) == [MORNING, MINUTE]
    assert json.loads(paths.parse_failures_file.read_text())["at"] == NOW.isoformat()
    standing.keep_failures(paths, [], NOW + timedelta(minutes=1))
    assert standing.read_failures(paths) == []


def test_two_programs_that_keep_their_failures_at_once_never_get_in_each_others_way(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The load of each minute writes the file while the morning's load is about to put its own in place.
    replace = Path.replace
    others = [MINUTE]

    def meanwhile(staged: Path, target: Path) -> Path:
        if others:
            standing.keep_failures(paths, [others.pop()], NOW)
            assert standing.read_failures(paths) == [MINUTE]
        return replace(staged, target)

    monkeypatch.setattr(Path, "replace", meanwhile)
    standing.keep_failures(paths, [MORNING], NOW)

    assert not others
    assert standing.read_failures(paths) == [MORNING]
    # Neither left anything beside it.
    assert [file.name for file in paths.parse_failures_file.parent.iterdir()] == ["parse_failures.json"]


def test_a_write_that_fails_part_way_leaves_the_file_as_it_was(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    standing.keep_failures(paths, [MORNING], NOW)

    def full(staged: Path, target: Path) -> Path:
        raise OSError("No space left on device")

    monkeypatch.setattr(Path, "replace", full)
    with pytest.raises(OSError, match="No space left"):
        standing.keep_failures(paths, [], NOW)

    assert standing.read_failures(paths) == [MORNING]
    assert [file.name for file in paths.parse_failures_file.parent.iterdir()] == ["parse_failures.json"]
