"""Where the parsers stand: the small file of what couldn't be read lately, which two programs write, the
games that are held and the games no load has tried."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import Environment, Paths
from swish.common.settings import load_settings
from swish.db import visit
from swish.parsers import standing
from swish.parsers.cli import PREGAME
from swish.parsers.standing import FailedFiles, Standing
from tests.helpers import make_paths
from tests.parsers.helpers import CELTICS_KNICKS, SavedGame, database, schedule_game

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


def stands(paths: Paths, now: datetime) -> Standing:
    with visit(paths) as db:
        return standing.standing(db, load_settings(paths).parsers.versions, now)


def log_load(paths: Paths, game: SavedGame, started_at: datetime, held_at: str | None = None) -> None:
    """Put one attempt to load a game into ops.game_loads, as the games parser would."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO ops.game_loads (load_id, game_id, started_at, status, held_at_step, "
            "parser_versions, file_ids, checks, gaps) "
            "SELECT coalesce(max(load_id), 0) + 1, ?, ?, ?, ?, '{}', [], '[]', '{}' FROM ops.game_loads",
            [game.game_id, started_at, "box_only" if held_at else "full", held_at],
        )


def test_the_parsers_whose_trouble_is_told_at_once_are_the_ones_read_during_the_day() -> None:
    assert set(standing.PREGAME) == {parser for parser, _ in PREGAME.values()}


@pytest.mark.parametrize(
    ("hours", "not_tried"),
    # Noon, 6:59 PM, 7 PM, 11:59 PM and midnight on November 20 in New York, five hours behind UTC.
    [(17, 0), (23.99, 0), (24, 0), (28.99, 0), (29, 1)],
)
def test_a_game_of_yesterday_is_not_missed_until_the_eastern_day_ends(
    tmp_path: Path, hours: float, not_tried: int
) -> None:
    paths = database(tmp_path)
    schedule_game(paths, CELTICS_KNICKS, game_date=date(2026, 11, 19))

    now = datetime(2026, 11, 20, tzinfo=UTC) + timedelta(hours=hours)

    assert stands(paths, now).not_tried == not_tried


def test_a_game_held_again_after_a_full_load_is_new_again(tmp_path: Path) -> None:
    paths = database(tmp_path)
    schedule_game(paths, CELTICS_KNICKS)

    def is_new(now: datetime) -> bool:
        [held] = stands(paths, now).held
        return held.is_new

    # Held the first morning for want of its play-by-play, and loaded in full that afternoon.
    log_load(paths, CELTICS_KNICKS, NOW, "events")
    assert is_new(NOW + timedelta(hours=1))
    log_load(paths, CELTICS_KNICKS, NOW + timedelta(hours=6))
    assert stands(paths, NOW + timedelta(hours=7)).held == []

    # Its second pull, two days later, is worse than the first.
    again = NOW + timedelta(days=2)
    log_load(paths, CELTICS_KNICKS, again, "box_score_test")
    assert is_new(again + timedelta(hours=1))

    # It is held still when it is tried a day and a half later, which is no news.
    log_load(paths, CELTICS_KNICKS, again + timedelta(hours=36), "box_score_test")
    assert not is_new(again + timedelta(hours=37))
