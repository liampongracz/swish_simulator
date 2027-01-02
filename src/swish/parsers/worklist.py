"""The work list: which archive files a parser still has to read.

The manifest, ops.source_files, has a row for every archive file. A file is due for its parser while
it waits there as pending, and again once the parser's version in config/parsers.toml is higher than
the version that last read it. Catching up after a gap, a reparse and the first load are all the same
list.

A parser ends each file in one of three ways: parsed, skipped with the reason, or failed with the
error. A file a collector's check turned down is skipped before any parser sees it, and stays so.

A pre-game file can list a game that isn't in core.games. The schedule may only be behind, so such a
file can be left waiting for it: its rows are written, it stays pending, and it is read again once a
schedule has been loaded, and not before. ``may_come`` says how long a file may wait. Past that the
listing is a mistake, a game a book dated wrong for one, and the file is marked with what it left out.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from typing import Any

import duckdb

from swish.archive import Companion, companion_of, read_content
from swish.common import EASTERN, Paths
from swish.parsers import queries

PENDING = "pending"
PARSED = "parsed"
SKIPPED = "skipped"
FAILED = "failed"

# Rows changed by one statement. One statement for many rows is many times faster in DuckDB.
BATCH_ROWS = 200

# How far ahead a game can be, and how long ago the file can have been fetched, for a game that isn't on
# the schedule to be waited for. The schedule is fetched every morning, so a game it still lacks two days
# after a file listed it isn't on its way.
WAIT_AHEAD = timedelta(days=14)
WAIT_FOR = timedelta(hours=48)


def is_due(
    status: str, waits: bool, read_by: str | None, read_version: int | None, parser: str, version: int
) -> bool:
    """Whether ``parser``, at ``version``, still has to read a file of this status, last read by
    ``read_by`` at ``read_version``. One that waits for the schedule isn't due, unless the version has
    gone up since it was read."""
    if status == PENDING and not waits:
        return True
    return read_by == parser and (read_version or 0) < version


@dataclass(frozen=True)
class ListedFile:
    """One archive file, as the manifest lists it."""

    file_id: int
    source: str
    endpoint: str
    # Below the data folder.
    path: str
    fetched_at: datetime
    status: str
    parser: str | None
    parser_version: int | None
    # The game the file is of, for a game's file.
    game_id: str | None = None
    # The day the file is about, for a file that is about one.
    game_date: date | None = None
    # True for a file fetched long after the fact, whose fetch time says nothing of when it was known.
    is_backfill: bool = False
    # True for a pending file that was read and waits for a game to be put on the schedule, while no
    # schedule has been loaded since.
    waits: bool = False

    @property
    def was_read(self) -> bool:
        """Whether a parser has read the file before, so that the tables may have its rows. When it can't
        be read again, those rows are still good."""
        return self.status == PARSED or (self.status == PENDING and self.parser is not None)

    @property
    def order(self) -> tuple[datetime, int]:
        """Sorts files oldest first."""
        return (self.fetched_at, self.file_id)

    def is_due(self, parser: str, version: int) -> bool:
        """Whether the parser still has to read the file."""
        return is_due(self.status, self.waits, self.parser, self.parser_version, parser, version)

    def is_good(self, parser: str, version: int) -> bool:
        """Whether the file can be read: a collector kept it, and this version of the parser hasn't
        failed on it."""
        if self.status == PENDING or self.is_due(parser, version):
            return True
        return self.status == PARSED or (self.status == SKIPPED and self.parser == parser)


@dataclass(frozen=True)
class Mark:
    """How a parser left one file."""

    file_id: int
    status: str
    # Why it was skipped, or what went wrong.
    note: str | None = None


def parsed(file: ListedFile) -> Mark:
    return Mark(file.file_id, PARSED)


def skipped(file: ListedFile, why: str) -> Mark:
    return Mark(file.file_id, SKIPPED, why)


def failed(file: ListedFile, error: Exception | str) -> Mark:
    return Mark(file.file_id, FAILED, str(error))


def waiting(file: ListedFile, why: str | None) -> Mark:
    """The file has been read and waits for the schedule. It is read again once one has been loaded."""
    return Mark(file.file_id, PENDING, why)


def may_come(file: ListedFile, day: date, now: datetime) -> bool:
    """Whether a game of ``day`` that ``file`` lists and the schedule lacks may still be put on it: a
    game of today or the next two weeks, in a file fetched in the last two days."""
    today = now.astimezone(EASTERN).date()
    return today <= day <= today + WAIT_AHEAD and file.fetched_at >= waits_since(now)


def waits_since(now: datetime | None) -> datetime:
    """The earliest a file can have been fetched and still wait for the schedule. With no time given,
    none waits."""
    return now - WAIT_FOR if now is not None else datetime.max.replace(tzinfo=UTC)


def listed(
    db: duckdb.DuckDBPyConnection, files: Sequence[tuple[str, str]], now: datetime | None = None
) -> list[ListedFile]:
    """Every file the manifest has of the given ``(source, endpoint)`` kinds, oldest first. A loader
    that leaves files waiting for the schedule gives ``now``, which those that still wait are told by."""
    values = [value for kind in files for value in kind]
    rows = db.execute(queries.listed_files(len(files)), [waits_since(now), *values]).fetchall()
    return sorted((ListedFile(*row) for row in rows), key=lambda file: file.order)


def still_due(
    db: duckdb.DuckDBPyConnection, file_ids: Iterable[int], parser: str, version: int, now: datetime
) -> set[int]:
    """Which of these files the parser still has to read. The morning's run and the react lane's can read
    the same files at once, each outside the database, so a loader asks this in the transaction that
    writes: a file that is no longer due was read by the other run, and its rows are that run's."""
    found: set[int] = set()
    for some in batched(file_ids, BATCH_ROWS):
        standing = db.execute(queries.FILES_NOW, [waits_since(now), list(some)]).fetchall()
        found |= {
            file_id
            for file_id, status, waits, read_by, read_version in standing
            if is_due(status, waits, read_by, read_version, parser, version)
        }
    return found


def due(
    db: duckdb.DuckDBPyConnection,
    files: Sequence[tuple[str, str]],
    parser: str,
    version: int,
    now: datetime | None = None,
) -> int:
    """How many files of the given ``(source, endpoint)`` kinds the parser still has to read. ``now`` is
    as in ``listed``."""
    values = [value for kind in files for value in kind]
    [(count,)] = db.execute(
        queries.due_files(len(files)), [*values, waits_since(now), parser, version]
    ).fetchall()
    return int(count)


def mark(
    db: duckdb.DuckDBPyConnection, marks: Iterable[Mark], parser: str, version: int, now: datetime
) -> None:
    """Write down how the parser left each file. Call it in the transaction that writes the file's rows."""
    for some in batched(marks, BATCH_ROWS):
        values: list[Any] = [value for one in some for value in (one.file_id, one.status, one.note)]
        db.execute(queries.mark_files(len(some)), [*values, parser, version, now])


class Record:
    """Reads the files the manifest lists, from the archive of record. In dev that is the live archive,
    which is read and never written."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths.of_record()

    def companion(self, file: ListedFile) -> Companion:
        """What the archive knows about the file: its season, its request and when it was fetched."""
        return companion_of(self._paths, file.path)

    def content(self, file: ListedFile) -> bytes:
        """The file's content exactly as it arrived."""
        return read_content(self._paths, self.companion(file))

    def read(self, file: ListedFile) -> tuple[Companion, bytes]:
        """What the archive knows about the file, and its content exactly as it arrived."""
        companion = self.companion(file)
        return companion, read_content(self._paths, companion)
