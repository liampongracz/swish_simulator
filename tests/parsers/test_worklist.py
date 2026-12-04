"""The work list: which archive files a parser still has to read, and how it leaves them."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from swish.archive import ArchiveError
from swish.db import transaction, visit
from swish.parsers import worklist
from swish.parsers.worklist import ListedFile, Record
from tests.helpers import FakeClock
from tests.parsers.helpers import NOW, database, save, statuses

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
