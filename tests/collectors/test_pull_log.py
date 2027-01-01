"""The pull log in the database is loaded from the plan files, and a rebuilt one matches the original."""

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, load_pending
from swish.archive import queries as archive_queries
from swish.collectors import CollectorError, daily, plans, pull_log, queries
from swish.collectors.fetcher import Answer, Fetcher
from swish.collectors.plans import PlannedPull
from swish.common import Paths
from swish.db import migrate, visit
from tests.collectors.helpers import DAILY, SETTINGS, SavedResponses, eastern, two_games_a_day
from tests.helpers import FakeClock, repo_paths

A_DAY = 1 + 16 + 16


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


def a_run(paths: Paths, transport: SavedResponses, time: FakeClock) -> None:
    daily.run(paths, DAILY, Fetcher(paths, SETTINGS, Archive(paths, time), transport, time), time)


def rows(paths: Paths, query: str = queries.PULLS) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(query).fetchall()


def statuses(paths: Paths) -> dict[str, int]:
    return dict(rows(paths, queries.COUNT_PULLS_BY_STATUS))


def test_every_planned_pull_gets_a_row_with_where_it_stands(home: Path, transport: SavedResponses) -> None:
    paths = repo_paths(home)
    migrate(paths)
    time = FakeClock(eastern(13, 6, 5))
    transport.instead["boxscorehustlev2"] = [Answer(200, b'{"boxScoreHustle": null}')]
    a_run(paths, transport, time)

    assert pull_log.load(paths, DAILY, time.now()) == A_DAY
    assert statuses(paths) == {"done": A_DAY - 1, "failed": 1}
    plan = plans.read_plan(paths, eastern(13, 6, 5).date())
    assert plan is not None
    assert [row[0] for row in rows(paths)] == [pull.pull_id for pull in plan.pulls]
    turned_down = next(row for row in rows(paths) if row[8] == "failed")
    # pull_id, source, endpoint, game_id, slot_at, reason, due_at, expires_at, status, attempts, last_error
    assert turned_down[1:3] == ("nba_stats", "boxscorehustlev2") and turned_down[5] == "repull"
    assert turned_down[6] == eastern(13, 6) and turned_down[7] is None
    assert turned_down[9:11] == (1, 'it has no "boxScoreHustle" part') and turned_down[11] is None
    the_schedule = rows(paths)[0]
    assert the_schedule[2] == "scheduleleaguev2" and the_schedule[3] is None
    assert the_schedule[4] == eastern(13, 6) and the_schedule[7] == eastern(14, 6)
    assert the_schedule[8] == "done" and the_schedule[11] is not None


def test_loading_again_brings_each_row_up_to_date(home: Path, transport: SavedResponses) -> None:
    paths = repo_paths(home)
    migrate(paths)
    time = FakeClock(eastern(13, 6, 5))
    transport.instead["boxscorehustlev2"] = [Answer(200, b'{"boxScoreHustle": null}')]
    a_run(paths, transport, time)
    pull_log.load(paths, DAILY, time.now())
    before = rows(paths)

    # Nothing has happened, so nothing changes.
    assert pull_log.load(paths, DAILY, time.now()) == A_DAY and rows(paths) == before

    # An hour on, the next run saves the file that was turned down. Its row follows.
    time.advance(3700)
    a_run(paths, transport, time)
    assert pull_log.load(paths, DAILY, time.now(), [eastern(13, 6, 5).date()]) == A_DAY
    assert statuses(paths) == {"done": A_DAY}
    changed = [new for old, new in zip(before, rows(paths), strict=True) if old != new]
    # The schedule pull was tried once more, and the hustle box score is done on its second try.
    assert [(row[2], row[8], row[9]) for row in changed] == [
        ("scheduleleaguev2", "done", 2),
        ("boxscorehustlev2", "done", 2),
    ]


def test_a_pull_log_rebuilt_from_the_plan_files_matches_the_one_before(
    home: Path, transport: SavedResponses
) -> None:
    paths = repo_paths(home)
    migrate(paths)
    for day in (12, 13, 14):
        a_run(paths, transport, FakeClock(eastern(day, 6, 5)))
    now = eastern(14, 7)
    assert pull_log.load(paths, DAILY, now) == 3 * A_DAY
    before = rows(paths)
    assert Counter(row[8] for row in before) == {"done": 3 * A_DAY}

    paths.database_file.unlink()
    migrate(paths)
    assert rows(paths) == []
    assert pull_log.load(paths, DAILY, now) == 3 * A_DAY
    assert rows(paths) == before


def _plan(paths: Paths, day: int, *pulls: PlannedPull) -> None:
    plan = plans.DayPlan(day=date(2026, 11, day), written_at=eastern(day, 6), pulls=pulls)
    paths.plan_file(plan.day).write_text(plan.to_json())


def _pull(pull_id: int, endpoint: str, day: int) -> PlannedPull:
    return PlannedPull(
        pull_id=pull_id,
        collector="games",
        source="nba_stats",
        endpoint=endpoint,
        reason="scheduled",
        due_at=eastern(day, 6),
    )


def test_two_pulls_with_the_same_id_fail_the_load_and_never_mix(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    _plan(paths, 12, _pull(1, "gamerotation", 12), _pull(2, "playbyplayv3", 12))
    _plan(paths, 13, _pull(2, "boxscorehustlev2", 13), _pull(3, "boxscoresummaryv3", 13))

    with pytest.raises(CollectorError) as both:
        pull_log.load(paths, DAILY, eastern(13, 7))
    assert "pull 2 is playbyplayv3 in the plan of 2026-11-12 and boxscorehustlev2 in the plan of " in str(
        both.value
    )
    # The rest is loaded, and the ID keeps its first pull.
    assert [(row[0], row[2]) for row in rows(paths)] == [
        (1, "gamerotation"),
        (2, "playbyplayv3"),
        (3, "boxscoresummaryv3"),
    ]

    # Loaded alone, the later day is held against what the pull log has already.
    with pytest.raises(CollectorError) as alone:
        pull_log.load_changed(paths, DAILY, eastern(13, 7))
    assert "pull 2" in str(alone.value)
    with pytest.raises(CollectorError) as alone:
        pull_log.load(paths, DAILY, eastern(13, 7), [date(2026, 11, 13)])
    assert "pull 2 is playbyplayv3, due 2026-11-12 11:00 UTC, in the pull log and boxscorehustlev2" in str(
        alone.value
    )
    assert [(row[0], row[2]) for row in rows(paths)][1] == (2, "playbyplayv3")


def test_more_pulls_than_one_visit_takes_are_all_loaded(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    many = [_pull(number, f"endpoint{number}", 12) for number in range(1, 2 * pull_log.BATCH_ROWS + 4)]
    _plan(paths, 12, *many)
    assert pull_log.load(paths, DAILY, eastern(13, 7)) == len(many)
    assert pull_log.load(paths, DAILY, eastern(13, 7)) == len(many) == len(rows(paths))


def test_each_file_in_the_list_of_archive_files_names_its_pull(home: Path, transport: SavedResponses) -> None:
    paths = repo_paths(home)
    migrate(paths)
    time = FakeClock(eastern(13, 6, 5))
    a_run(paths, transport, time)
    load_pending(paths)
    pull_log.load(paths, DAILY, time.now())

    files = rows(paths, archive_queries.ARCHIVE_FACTS)
    pulls = {row[0]: row for row in rows(paths)}
    assert len(files) == A_DAY
    # source, endpoint and game_id of each file are those of the pull it names.
    assert all((file[1], file[2], file[4]) == pulls[file[11]][1:4] for file in files)


def test_loading_with_no_plans_writes_nothing(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    assert pull_log.load(paths, DAILY, eastern(13, 6, 5)) == 0 and rows(paths) == []
