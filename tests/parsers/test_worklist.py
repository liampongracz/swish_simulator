"""The work list: which archive files a parser still has to read, and how it leaves them."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from swish.archive import ArchiveError
from swish.common import ParserVersions
from swish.db import transaction, visit
from swish.parsers import worklist
from swish.parsers.standing import standing
from swish.parsers.worklist import ListedFile, Record
from tests.helpers import FakeClock
from tests.parsers.helpers import NOW, SPURS_ROCKETS, database, rows, save, schedule_game, statuses

AT = datetime(2026, 11, 19, tzinfo=UTC)


def listed(status: str, parser: str | None = None, version: int | None = None) -> ListedFile:
    return ListedFile(1, "nba_stats", "playerindex", "archive/x.json.gz", AT, status, parser, version)


def test_a_file_is_due_while_it_waits_and_again_once_its_parsers_version_is_raised() -> None:
    assert listed("pending").is_due("reference", 1)
    assert not listed("parsed", "reference", 1).is_due("reference", 1)
    assert listed("parsed", "reference", 1).is_due("reference", 2)
    assert listed("skipped", "reference", 1).is_due("reference", 2)
    assert listed("failed", "reference", 1).is_due("reference", 2)
    assert not listed("failed", "reference", 2).is_due("reference", 2)
    # A file a collector's check turned down was never a parser's, whatever the version.
    assert not listed("skipped").is_due("reference", 9)


def test_a_file_is_good_unless_a_collector_turned_it_down_or_this_version_failed_on_it() -> None:
    assert listed("pending").is_good("reference", 1)
    assert listed("parsed", "reference", 1).is_good("reference", 1)
    # Skipped by the parser, because a newer copy was read: still a file that can be read.
    assert listed("skipped", "reference", 1).is_good("reference", 1)
    assert not listed("skipped").is_good("reference", 1)
    assert not listed("failed", "reference", 1).is_good("reference", 1)
    assert listed("failed", "reference", 1).is_good("reference", 2)


def test_a_game_may_come_for_two_weeks_ahead_and_two_days_after_the_fetch() -> None:
    file = listed("pending")
    # AT is the evening of 18 November in the East.
    today = date(2026, 11, 18)
    for days, comes in ((-1, False), (0, True), (14, True), (15, False)):
        assert worklist.may_come(file, today + timedelta(days=days), AT) is comes
    next_week = today + timedelta(days=7)
    assert worklist.may_come(file, next_week, AT + timedelta(hours=48))
    assert not worklist.may_come(file, next_week, AT + timedelta(hours=48, seconds=1))


def test_a_file_that_waits_for_the_schedule_is_due_once_one_is_loaded_or_it_has_waited_long_enough(
    home: Path,
) -> None:
    paths = database(home)
    schedule_game(paths, SPURS_ROCKETS, loaded_at=AT)
    kinds = [("nba_stats", "playerindex")]
    save(paths, FakeClock(AT), "playerindex", b"{}", season="2026-27")

    def due(now: datetime | None, version: int = 1) -> bool:
        with visit(paths) as db:
            (file,) = worklist.listed(db, kinds, now)
            assert worklist.due(db, kinds, "reference", version, now) == file.is_due("reference", version)
        assert file.status == "pending" and file.is_good("reference", version)
        return file.is_due("reference", version)

    minute = timedelta(minutes=1)
    assert due(AT + minute)
    with visit(paths) as db, transaction(db):
        (file,) = worklist.listed(db, kinds)
        worklist.mark(db, [worklist.waiting(file, "Left out.")], "reference", 1, AT + minute)
    assert not due(AT + 2 * minute) and not due(AT + worklist.WAIT_FOR)
    assert due(AT + worklist.WAIT_FOR + minute)
    # Raising the version reads it again, and so does a caller that knows of no file that waits.
    assert due(AT + 2 * minute, version=2) and due(None)
    rows(paths, "UPDATE core.games SET loaded_at = ? RETURNING game_id", AT + 3 * minute)
    assert due(AT + 4 * minute)


def test_where_the_parsers_stand_leaves_out_a_file_that_waits_until_it_has_waited_long_enough(
    home: Path,
) -> None:
    paths = database(home)
    schedule_game(paths, SPURS_ROCKETS, loaded_at=AT)
    save(paths, FakeClock(AT), "odds", b"{}", source="odds_api", season="2026-27")
    versions = ParserVersions(odds=3)
    hours = timedelta(hours=1)

    def files_waiting(now: datetime, versions: ParserVersions = versions) -> dict[str, int]:
        """The files the health summary would say were passed over."""
        with visit(paths) as db:
            return standing(db, versions, now).waiting

    # Nothing has read it for two hours, so it was passed over.
    assert files_waiting(AT + 2 * hours) == {"odds": 1}
    with visit(paths) as db, transaction(db):
        (file,) = worklist.listed(db, [("odds_api", "odds")])
        worklist.mark(db, [worklist.waiting(file, "Left out.")], "odds", 3, AT + 2 * hours)

    # Read, and left waiting for the schedule: nothing is wrong, for as long as it may wait.
    assert files_waiting(AT + 3 * hours) == {}
    assert files_waiting(AT + worklist.WAIT_FOR) == {}
    # After that it should have been read a last time and marked.
    assert files_waiting(AT + worklist.WAIT_FOR + hours) == {"odds": 1}
    # A higher version of the parser has to read it at once, and so does anybody after a new schedule.
    assert files_waiting(AT + 3 * hours, ParserVersions(odds=4)) == {"odds": 1}
    rows(paths, "UPDATE core.games SET loaded_at = ? RETURNING game_id", AT + 3 * hours)
    assert files_waiting(AT + 4 * hours) == {"odds": 1}


def test_the_list_holds_the_kinds_asked_for_oldest_first_and_marks_are_written_back(home: Path) -> None:
    paths, clock = database(home), FakeClock(AT)
    first = save(paths, clock, "playerindex", b'{"a": 1}', season="2026-27")
    clock.advance(60)
    other = save(paths, clock, "boxscoretraditionalv3", b'{"b": 1}', season="2026-27")
    second = save(paths, clock, "drafthistory", b'{"c": 1}')
    clock.time = AT.replace(year=2025)
    oldest = save(paths, clock, "playerindex", b'{"d": 1}', season="2026-27")
    third = save(paths, clock, "scheduleleaguev2", b'{"e": 1}', source="nba_live", season="2026-27")

    kinds = [("nba_stats", "playerindex"), ("nba_stats", "drafthistory"), ("nba_live", "scheduleleaguev2")]
    with visit(paths) as db:
        files = worklist.listed(db, kinds)
    assert [file.file_id for file in files] == [oldest, third, first, second]
    assert {(file.status, file.parser, file.parser_version) for file in files} == {("pending", None, None)}
    assert files[0].path.startswith("archive/nba_stats/playerindex/2026-27/")

    record = Record(paths)
    assert record.content(files[0]) == b'{"d": 1}'
    assert record.companion(files[1]).season == "2026-27" and record.companion(files[3]).season is None

    with visit(paths) as db, transaction(db):
        marks = [
            worklist.parsed(files[0]),
            worklist.skipped(files[2], "A newer player index was read."),
            worklist.failed(files[3], ValueError("it isn't JSON")),
        ]
        worklist.mark(db, marks, "reference", 3, NOW)
    assert statuses(paths) == {
        oldest: ("parsed", "reference", 3, None),
        first: ("skipped", "reference", 3, "A newer player index was read."),
        second: ("failed", "reference", 3, "it isn't JSON"),
        third: ("pending", None, None, None),
        other: ("pending", None, None, None),
    }
    with visit(paths) as db:
        [(parsed_at,)] = db.execute(
            "SELECT DISTINCT parsed_at FROM ops.source_files WHERE parsed_at IS NOT NULL"
        ).fetchall()
        again = worklist.listed(db, kinds)
    assert parsed_at == NOW
    assert [file.is_due("reference", 3) for file in again] == [False, True, False, False]
    # The count of what is still to read says the same, and a higher version puts every file back.
    reference = [("nba_stats", "playerindex"), ("nba_stats", "drafthistory")]
    with visit(paths) as db:
        assert worklist.due(db, kinds, "reference", 3) == 1
        assert worklist.due(db, reference, "reference", 3) == 0
        assert worklist.due(db, reference, "reference", 4) == 3

    # A file that has gone from the archive can't be read, and says so.
    (paths.data / files[0].path).unlink()
    with pytest.raises(ArchiveError, match="can't be read"):
        record.content(files[0])
